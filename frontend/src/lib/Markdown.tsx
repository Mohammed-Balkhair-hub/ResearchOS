import { memo, useMemo, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import { ArrowUpRight } from 'lucide-react';
import type { ChatSource } from '../api/client';
import { Popover } from './ui';

const PROTECTED = /(```[\s\S]*?```|`[^`\n]*`|\$\$[\s\S]*?\$\$|\$[^$\n]+\$)/g;
const CITE_PREFIX = '#ros-cite-';
const PAGE_PREFIX = '#ros-page-';

/**
 * Normalises model output before it reaches the Markdown parser:
 *  - \( … \) and \[ … \] LaTeX delimiters become $ … $ / $$ … $$ (what remark-math reads)
 *  - [3] / [1, 4] citation markers become links the renderer turns into chips
 * Code spans and math are left untouched.
 */
export function prepareMarkdown(text: string, citations: boolean, pages = false): string {
  let src = text.replace(/\\\[([\s\S]+?)\\\]/g, (_m, body: string) => `\n$$\n${body.trim()}\n$$\n`);
  src = src.replace(/\\\(([\s\S]+?)\\\)/g, (_m, body: string) => `$${body.trim()}$`);
  if (!citations && !pages) return src;
  return src
    .split(PROTECTED)
    .map((part, i) => {
      if (i % 2 === 1) return part;
      if (pages) part = part.replace(/\bpp?\.\s?(\d{1,4})(?:\s?[-–]\s?\d{1,4})?/g, (m, n: string) => `[${m}](${PAGE_PREFIX}${n})`);
      if (!citations) return part;
      return part.replace(/\[(\d{1,3}(?:\s*[,;]\s*\d{1,3})*)\](?!\()/g, (_m, nums: string) =>
        nums
          .split(/\s*[,;]\s*/)
          .map((n) => `[${n}](${CITE_PREFIX}${n})`)
          .join(''),
      );
    })
    .join('');
}

function CitationChip({
  n,
  source,
  onOpenPaper,
}: {
  n: number;
  source: ChatSource | undefined;
  onOpenPaper?: (paperId: string) => void;
}) {
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  if (!source) {
    return <sup className="mx-0.5 text-[11px] font-semibold text-ink-3">[{n}]</sup>;
  }
  return (
    <>
      <button
        ref={ref}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-label={`Source ${n}: ${source.title}`}
        className="relative mx-0.5 inline-flex h-[18px] min-w-[18px] -translate-y-px items-center justify-center rounded-md bg-brand px-1 align-middle text-[11px] font-bold leading-none text-white hover:bg-brand-hover dark:bg-brand-hover dark:hover:bg-brand"
      >
        {n}
        {/* Enlarged hit area for touch */}
        <span className="absolute -inset-[13px]" aria-hidden="true" />
      </button>
      <Popover open={open} onClose={() => setOpen(false)} anchor={ref} width={340} label={`Source ${n}`}>
        <div className="p-3.5">
          <div className="text-[13px] font-semibold leading-snug text-ink">{source.title}</div>
          <div className="mt-0.5 text-xs text-ink-2">
            {[source.authors_short, source.year, source.section].filter(Boolean).join(' · ')}
          </div>
          {source.snippet && (
            <blockquote className="mt-2.5 border-l-[3px] border-teal pl-2.5 text-xs leading-relaxed text-ink-2">
              {source.snippet}
            </blockquote>
          )}
          {onOpenPaper && (
            <button
              type="button"
              className="btn btn-outline mt-3 w-full"
              onClick={() => {
                setOpen(false);
                onOpenPaper(source.paper_id);
              }}
            >
              Open paper
              <ArrowUpRight size={15} aria-hidden="true" />
            </button>
          )}
        </div>
      </Popover>
    </>
  );
}

interface MarkdownProps {
  children: string;
  /** When given, [n] markers become interactive citation chips. */
  sources?: ChatSource[];
  onOpenPaper?: (paperId: string) => void;
  /** When given, page references like "p. 4" become buttons that call this with the page number. */
  onPage?: (page: number) => void;
  className?: string;
}

function MarkdownImpl({ children, sources, onOpenPaper, onPage, className = '' }: MarkdownProps) {
  const text = useMemo(() => prepareMarkdown(children, sources !== undefined, onPage !== undefined), [children, sources, onPage]);
  const byNumber = useMemo(() => {
    const map = new Map<number, ChatSource>();
    for (const s of sources ?? []) map.set(s.n, s);
    return map;
  }, [sources]);

  const components = useMemo<Components>(
    () => ({
      a({ href, children: kids }) {
        if (href && href.startsWith(CITE_PREFIX)) {
          const n = Number(href.slice(CITE_PREFIX.length));
          return <CitationChip n={n} source={byNumber.get(n)} onOpenPaper={onOpenPaper} />;
        }
        if (href && href.startsWith(PAGE_PREFIX) && onPage) {
          const page = Number(href.slice(PAGE_PREFIX.length));
          return (
            <button type="button" className="rounded bg-surface-alt px-1 font-semibold text-link hover:underline" onClick={() => onPage(page)}>
              {kids as ReactNode}
            </button>
          );
        }
        return (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {kids as ReactNode}
          </a>
        );
      },
    }),
    [byNumber, onOpenPaper, onPage],
  );

  return (
    <div className={`md ${className}`}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false, output: 'html' }]]}
        components={components}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

export const Markdown = memo(MarkdownImpl);
