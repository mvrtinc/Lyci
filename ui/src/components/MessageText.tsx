import type { ReactNode } from "react";

function inline(text: string, keyPrefix: string): ReactNode[] {
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\)|https?:\/\/[^\s<]+)/g;
  const nodes: ReactNode[] = [];
  let last = 0;
  let match: RegExpExecArray | null;
  let index = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) nodes.push(text.slice(last, match.index));
    const token = match[0];
    const key = `${keyPrefix}-${index++}`;

    if (token.startsWith("**")) {
      nodes.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith("`")) {
      nodes.push(<code key={key}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith("[")) {
      const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);
      if (link && /^https?:\/\//i.test(link[2])) {
        nodes.push(
          <a key={key} href={link[2]} target="_blank" rel="noreferrer noopener">
            {link[1]}
          </a>,
        );
      } else {
        nodes.push(token);
      }
    } else {
      nodes.push(
        <a key={key} href={token} target="_blank" rel="noreferrer noopener">
          {token}
        </a>,
      );
    }
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

function block(text: string, keyPrefix: string): ReactNode {
  const lines = text.split("\n");
  const result: ReactNode[] = [];
  let list: string[] = [];

  const flush = () => {
    if (list.length === 0) return;
    result.push(
      <ul key={`${keyPrefix}-list-${result.length}`}>
        {list.map((item, index) => (
          <li key={`${keyPrefix}-li-${index}`}>{inline(item, `${keyPrefix}-li-${index}`)}</li>
        ))}
      </ul>,
    );
    list = [];
  };

  lines.forEach((line, index) => {
    const bullet = /^\s*[-*•]\s+(.*)$/.exec(line);
    if (bullet) {
      list.push(bullet[1]);
      return;
    }
    flush();
    if (line.trim() === "") return;
    result.push(<p key={`${keyPrefix}-p-${index}`}>{inline(line, `${keyPrefix}-p-${index}`)}</p>);
  });
  flush();
  return <>{result}</>;
}

export function MessageText({ text }: { text: string }) {
  const parts = text.split(/```/);
  return (
    <div className="prose-lyci">
      {parts.map((part, index) => {
        if (index % 2 === 1) {
          const lines = part.replace(/^[a-zA-Z0-9_+-]*\n/, "");
          return (
            <pre key={`code-${index}`}>
              <code>{lines.replace(/\n$/, "")}</code>
            </pre>
          );
        }
        return <span key={`text-${index}`}>{block(part, `b-${index}`)}</span>;
      })}
    </div>
  );
}
