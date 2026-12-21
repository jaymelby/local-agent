import React from "react";
import { createRoot } from "react-dom/client";
import { Renderer, createParser } from "@openuidev/react-lang";
import { ThemeProvider } from "@openuidev/react-ui";
import "@openuidev/react-ui/index.css";
import "./widget.css";
import { localAgentOpenUILibrary } from "./library.js";

const parser = createParser(localAgentOpenUILibrary.toJSONSchema());
const roots = new WeakMap();

export function cleanOpenUIResponse(raw) {
  if (!raw || typeof raw !== "string") return "";
  let s = raw.trim();
  // Strip optional markdown code fences if a local model wraps openui-lang in ```openui ... ```
  const fenceMatch = s.match(/^```(?:openui(?:-lang)?|text)?\s*\n([\s\S]*?)\n```\s*$/i);
  if (fenceMatch) {
    s = fenceMatch[1].trim();
  }
  // If model prepended a brief sentence before `root = Card(...)`, extract from `root =` onward
  const rootIdx = s.search(/^root\s*=\s*Card\s*\(/m);
  if (rootIdx > 0) {
    s = s.slice(rootIdx).trim();
  }
  return s;
}

export function looksLikeOpenUI(raw, isStreaming = false) {
  const cleaned = cleanOpenUIResponse(raw);
  if (!cleaned) return false;
  if (!/^root\s*=\s*Card\s*\(/m.test(cleaned)) {
    return false;
  }
  if (isStreaming) {
    return true;
  }
  try {
    const parsed = parser.parse(cleaned);
    return Boolean(parsed && parsed.root);
  } catch {
    return false;
  }
}

class OpenUIErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error) {
    return { error };
  }
  componentDidUpdate(prevProps) {
    if (prevProps.response !== this.props.response && this.state.error) {
      this.setState({ error: null });
    }
  }
  render() {
    if (this.state.error) {
      return (
        <div className="openui-error-fallback">
          OpenUI render error: {String(this.state.error?.message || this.state.error)}
        </div>
      );
    }
    return this.props.children;
  }
}

function OpenUISurface({ response, isStreaming, onAction }) {
  const cleaned = cleanOpenUIResponse(response);
  return (
    <div className="openui-host">
      <ThemeProvider mode="dark">
        <OpenUIErrorBoundary response={cleaned}>
          <Renderer
            library={localAgentOpenUILibrary}
            response={cleaned}
            isStreaming={Boolean(isStreaming)}
            onAction={onAction}
            publishObservability={false}
          />
        </OpenUIErrorBoundary>
      </ThemeProvider>
    </div>
  );
}

export function mount(container, { response, isStreaming = false, onAction } = {}) {
  if (!container) return;
  let root = roots.get(container);
  if (!root) {
    root = createRoot(container);
    roots.set(container, root);
  }
  root.render(
    <OpenUISurface
      response={response || ""}
      isStreaming={Boolean(isStreaming)}
      onAction={onAction}
    />
  );
}

export function unmount(container) {
  if (!container) return;
  const root = roots.get(container);
  if (root) {
    root.unmount();
    roots.delete(container);
  }
}

export const version = "1.0.0";
