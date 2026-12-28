import { HoverCard, HoverCardContent, HoverCardTrigger } from '@/components/ui/hover-card';
import { Badge } from '@/components/ui/badge';
import { Separator } from '@/components/ui/separator';
import { Brain, FileText, MessageSquare, ExternalLink } from 'lucide-react';
import { cn } from '@/lib/utils';
import { Favicon } from '@/components/ui/search-tool';

interface CitationSource {
  id: string;
  content: string;
  similarity?: number;
  metadata?: any;
  filename?: string;
  type?: string;
  role?: string;
  created_at?: string;
  domain?: string;
}

interface CitationHoverCardProps {
  citationNumber: number;
  source: CitationSource;
  className?: string;
  displayLabel?: string;
}

export function CitationHoverCard({
  citationNumber,
  source,
  className,
  displayLabel,
}: CitationHoverCardProps) {
  const getSourceIcon = () => {
    if (source.type === 'summary' || !source.filename) {
      return Brain;
    }
    if (source.role) {
      return MessageSquare;
    }
    return FileText;
  };

  const getSourceType = () => {
    if (source.type === 'summary') return 'Memory Summary';
    if (source.role) return 'Previous Message';
    if (source.filename) return 'Document';
    return 'Source';
  };

  const getSourceColor = () => {
    if (source.type === 'summary') return 'text-purple-400 border-purple-400/20';
    if (source.role) return 'text-green-400 border-green-400/20';
    if (source.filename) return 'text-blue-400 border-blue-400/20';
    return 'text-gray-400 border-gray-400/20';
  };

  const Icon = getSourceIcon();

  return (
    <HoverCard>
      <HoverCardTrigger asChild>
        <button className={cn(
          "inline-flex items-center justify-center px-2 py-0.5 text-xs font-medium text-foreground bg-neutral-500/50 hover:bg-neutral-500/70 rounded-full transition-colors mx-0.5 align-baseline",
          className
        )}>
          {source.type === 'web' && displayLabel ? (
            <>
              <Favicon domain={source.domain} className="h-3 w-3 mr-1" />
              {displayLabel}
            </>
          ) : (
            displayLabel || citationNumber
          )}
        </button>
      </HoverCardTrigger>
      <HoverCardContent
        className={cn(
          // max-md: not portaled, so a fixed w-80 (320px) is wider than the message column at a
          // 320px viewport and gets clipped by the chat's overflow-x.
          "w-80 p-4 border-2 bg-neutral-300/70 dark:bg-neutral-700/70 max-md:w-[calc(100vw-2rem)]",
          getSourceColor()
        )}
        side="top"
        align="start"
      >
        <div className="space-y-3">
          {/* Header */}
          <div className="flex items-center gap-2">
            <Icon className="h-4 w-4" />
            <div className="flex-1">
              <div className="flex items-center gap-2">
                <Badge variant="outline" className="text-xs">
                  [{citationNumber}]
                </Badge>
                <span className="text-sm font-medium">
                  {getSourceType()}
                </span>
              </div>
              {source.filename && (
                <div className="text-xs text-muted-foreground mt-1">
                  {source.filename}
                </div>
              )}
            </div>
          </div>

          <Separator />

          {/* Content Preview */}
          <div className="space-y-2">
            <div className="text-sm leading-relaxed">
              {source.content.length > 200
                ? `${source.content.substring(0, 200)}...`
                : source.content
              }
            </div>

            {/* Metadata */}
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <div className="flex items-center gap-3">
                {source.similarity && (
                  <span>Similarity: {(source.similarity * 100).toFixed(1)}%</span>
                )}
                {source.created_at && (
                  <span>
                    {new Date(source.created_at).toLocaleDateString()}
                  </span>
                )}
              </div>

              {source.filename && (
                <ExternalLink className="h-3 w-3" />
              )}
            </div>
          </div>

          {/* Additional Info */}
          {source.metadata && (
            <>
              <Separator />
              <div className="text-xs text-muted-foreground">
                {source.metadata.page && `Page ${source.metadata.page}`}
                {source.metadata.page && source.metadata.confidence && ' • '}
                {source.metadata.confidence && `Confidence: ${(source.metadata.confidence * 100).toFixed(1)}%`}
              </div>
            </>
          )}
        </div>
      </HoverCardContent>
    </HoverCard>
  );
}

export default CitationHoverCard;
