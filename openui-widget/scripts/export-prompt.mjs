import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createParser } from "@openuidev/react-lang";
import { localAgentOpenUILibrary } from "../src/library.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const outFile = path.resolve(__dirname, "../../src/local_agent/static/openui/openui_prompt.txt");
fs.mkdirSync(path.dirname(outFile), { recursive: true });

// Compact, 9B-friendly authentic openui-lang prompt (~2.2K chars instead of 9.2K)
// Verified against localAgentOpenUILibrary.toJSONSchema() at build time.
const EXAMPLE = [
  "root = Card([hdr, summary, chart, tbl, next])",
  'hdr = CardHeader("Downloads Breakdown", "Top folders by size")',
  'summary = Callout("info", "2.25 GB across 4 categories", "Largest folder is Software_Installers (1.76 GB).")',
  'chart = HorizontalBarChart(["Software_Installers", "StabilityMatrix", "Media", "Insurance_Legal"], [Series("Size (MB)", [1762, 360, 109, 62])])',
  'tbl = Table([Col("Folder", ["Software_Installers", "StabilityMatrix", "Media", "Insurance_Legal"]), Col("Files", [14, 1, 12, 13], "number"), Col("Size (MB)", [1762, 360, 109, 62], "number")])',
  'next = FollowUpBlock([FollowUpItem("Find exact duplicate files in Downloads"), FollowUpItem("Inspect Software_Installers folder")])',
].join("\n");

// Self-verify the example parses cleanly against the real Thesys OpenUI library schema!
const parser = createParser(localAgentOpenUILibrary.toJSONSchema());
const check = parser.parse(EXAMPLE);
if (!check?.root || (check.meta?.errors?.length || 0) > 0) {
  throw new Error("OpenUI prompt example failed validation: " + JSON.stringify(check?.meta?.errors));
}

const prompt = `Rich UI mode (OpenUI) is ENABLED.
After gathering any needed facts with read-only tools, output your FINAL TEXT RESPONSE directly in openui-lang (do NOT call write_text_file or any tool to return your answer, and do NOT wrap output in markdown code fences).

## openui-lang Rules
1. One assignment per line: \`name = Component(arg1, arg2, ...)\`
2. Line 1 MUST be \`root = Card([hdr, ...])\` referencing every component you define.
3. Arguments are POSITIONAL (never \`key: value\`). Strings use double quotes \`"..."\`.
4. Every variable referenced in \`Card([...])\` MUST be defined on its own line.

## Available Components (exact positional signatures)
- Card(children: Component[]) — Root vertical container
- CardHeader(title?: string, subtitle?: string) — Header at top of Card
- TextContent(text: string, size?: "small" | "default" | "large") — Markdown text block
- Callout(variant: "info" | "warning" | "error" | "success" | "neutral", title: string, description: string) — Highlight banner
- Table(columns: Col[]) — Data table; each Col has equal-length data array
- Col(label: string, data: any[], type?: "string" | "number") — One table column
- HorizontalBarChart(labels: string[], series: Series[]) — Horizontal bar chart (great for ranked sizes/counts)
- BarChart(labels: string[], series: Series[]) — Vertical bar chart
- PieChart(labels: string[], values: number[], variant?: "pie" | "donut") — Pie/donut breakdown
- Series(category: string, values: number[]) — Numeric data series for bar charts
- ListBlock(items: ListItem[], variant?: "number") — Structured list
- ListItem(title: string, subtitle?: string) — Row inside ListBlock
- Tabs(items: TabItem[]) — Interactive tabbed container
- TabItem(value: string, trigger: string, content: Component[]) — One tab (unique value, label trigger, child array)
- TagBlock(tags: string[], size?: "sm" | "md") — Compact badge/chip strip
- Separator() — Horizontal visual divider
- FollowUpBlock(items: FollowUpItem[]) — Optional 2-3 clickable follow-up prompts at bottom
- FollowUpItem(text: string) — Clickable follow-up chip

## Valid Example
${EXAMPLE}
`;

fs.writeFileSync(outFile, prompt, "utf8");
console.log(`Exported verified 9B OpenUI prompt (${prompt.length} chars) -> ${outFile}`);
