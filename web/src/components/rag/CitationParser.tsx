import { CitationHoverCard } from './CitationHoverCard';
import { useContextStore } from '@/store/contextStore';

interface CitationParserProps {
  content: string;
  className?: string;
  sources?: Array<any> | undefined;
}

export function CitationParser({ content, className, sources = [] }: CitationParserProps) {
  const { activeContext } = useContextStore();

  // Parse content and extract citations
  const parseContent = (text: string) => {
    const parts: Array<{ type: 'text' | 'citation', content: string, number?: number }> = [];
    const citationRegex = /\[(\d+)\]/g;
    let lastIndex = 0;
    let match;

    while ((match = citationRegex.exec(text)) !== null) {
      // Add text before citation
      if (match.index > lastIndex) {
        parts.push({
          type: 'text',
          content: text.slice(lastIndex, match.index)
        });
      }

      // Add citation
      const citationNumber = parseInt(match[1] || '0');
      parts.push({
        type: 'citation',
        content: match[0],
        number: citationNumber
      });

      lastIndex = match.index + match[0].length;
    }

    // Add remaining text
    if (lastIndex < text.length) {
      parts.push({
        type: 'text',
        content: text.slice(lastIndex)
      });
    }

    return parts;
  };

  // Get source for citation number
  const getCitationSource = (citationNumber: number) => {
    // Web sources carry their prompt rank (`index`, offset past document chunks); documents
    // fall back to positional order.
    const messageSource =
      sources.find((s: any) => s?.index === citationNumber) || sources[citationNumber - 1];
    if (messageSource) {
      return {
        ...messageSource,
        type: messageSource.type || 'web',
        content: messageSource.snippet || messageSource.title || messageSource.source || 'Web source',
      };
    }
    if (!activeContext) return null;

    // Create a flat array of all sources with citation numbers
    const allSources: Array<any> = [];

    // Add summaries
    if (activeContext.summaries) {
      activeContext.summaries.forEach((summary: Record<string, unknown>, index: number) => {
        allSources.push({ ...summary, citationNumber: index + 1 });
      });
    }

    // Add file chunks
    if (activeContext.file_chunks) {
      activeContext.file_chunks.forEach((chunk: Record<string, unknown>, index: number) => {
        const offset = activeContext.summaries?.length || 0;
        allSources.push({ ...chunk, citationNumber: offset + index + 1 });
      });
    }

    // Add recent messages
    if (activeContext.recent_messages) {
      activeContext.recent_messages.forEach((message: Record<string, unknown>, index: number) => {
        const offset = (activeContext.summaries?.length || 0) + (activeContext.file_chunks?.length || 0);
        allSources.push({ ...message, citationNumber: offset + index + 1 });
      });
    }

    return allSources.find(source => source.citationNumber === citationNumber) || null;
  };

  const parsedParts = parseContent(content);

  return (
    <span className={className}>
      {parsedParts.map((part, index) => {
        if (part.type === 'text') {
          return <span key={index}>{part.content}</span>;
        } else if (part.type === 'citation' && part.number) {
          const source = getCitationSource(part.number);
          if (source) {
            const domain = source.domain || (() => {
              try { return new URL(source.source).hostname.replace(/^www\./, ''); } catch { return ''; }
            })();
            return (
              <CitationHoverCard
                key={index}
                citationNumber={part.number}
                source={source}
                displayLabel={source.type === 'web' && domain ? domain : undefined}
              />
            );
          } else {
            // Fallback: show citation number without hover card
            return (
              <span key={index} className="inline-flex items-center justify-center w-5 h-5 text-xs font-medium text-muted-foreground bg-muted/50 rounded border mx-0.5">
                {part.number}
              </span>
            );
          }
        }
        return null;
      })}
    </span>
  );
}

export default CitationParser;
