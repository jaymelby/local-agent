import { createLibrary } from "@openuidev/react-lang";
import { openuiChatLibrary } from "@openuidev/react-ui/genui-lib";

const PICKED_COMPONENTS = [
  "Card",
  "CardHeader",
  "TextContent",
  "Callout",
  "Separator",
  "CodeBlock",
  "Table",
  "Col",
  "BarChart",
  "HorizontalBarChart",
  "PieChart",
  "Series",
  "Slice",
  "ListBlock",
  "ListItem",
  "Tabs",
  "TabItem",
  "TagBlock",
  "Tag",
  "FollowUpBlock",
  "FollowUpItem",
];

export const localAgentOpenUILibrary = createLibrary({
  root: "Card",
  components: PICKED_COMPONENTS.map((name) => {
    const comp = openuiChatLibrary.components[name];
    if (!comp) {
      throw new Error(`Missing component in openuiChatLibrary: ${name}`);
    }
    return comp;
  }),
  componentGroups: [
    {
      name: "Layout & Text",
      components: ["Card", "CardHeader", "TextContent", "Callout", "Separator", "CodeBlock"],
    },
    {
      name: "Tables & Lists",
      components: ["Table", "Col", "ListBlock", "ListItem", "Tabs", "TabItem", "TagBlock", "Tag"],
    },
    {
      name: "Charts",
      components: ["BarChart", "HorizontalBarChart", "PieChart", "Series", "Slice"],
    },
    {
      name: "Follow-ups",
      components: ["FollowUpBlock", "FollowUpItem"],
    },
  ],
});

export const localAgentPromptOptions = {
  preamble:
    "Rich UI mode (OpenUI) is ENABLED. After calling any needed tools, write your final answer ONLY in openui-lang (no surrounding prose and no ``` code fences). Start with `root = Card([...])`.",
  additionalRules: [
    "Always begin with `root = Card([...])` and put `CardHeader(\"Title\", \"Subtitle\")` as the first child.",
    "Use `Table([Col(...)])` for structured file lists, duplicate reports, NAS comparisons, or expenses.",
    "Use `BarChart`, `HorizontalBarChart`, or `PieChart` whenever presenting numeric comparisons (file sizes, folder totals, expense categories, disk usage).",
    "Use `Callout` for headline takeaways or warnings, and `TextContent` for short markdown prose.",
    "Optionally include a `FollowUpBlock([FollowUpItem(...)])` at the end with 2-3 helpful next actions.",
    "Every variable referenced inside `Card([...])` or another component MUST be defined on its own line.",
  ],
  examples: [
    [
      "root = Card([hdr, summary, chart, tbl, next])",
      'hdr = CardHeader("Downloads Breakdown", "Top folders by size")',
      'summary = Callout("info", "3.41 GB across 4 categories", "Largest folder is Installers (1.84 GB).")',
      'chart = HorizontalBarChart(["Installers", "Finance", "Photos", "Docs"], [Series("Size (MB)", [1840, 620, 540, 410])])',
      'tbl = Table([Col("Folder", ["Installers", "Finance", "Photos", "Docs"]), Col("Files", [14, 22, 85, 31], "number"), Col("Size (MB)", [1840, 620, 540, 410], "number")])',
      'next = FollowUpBlock([FollowUpItem("Find exact duplicate files in Downloads"), FollowUpItem("Inspect largest installers")])',
    ].join("\n"),
  ],
};
