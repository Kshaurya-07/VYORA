import React, { useState } from 'react';
import { X } from 'lucide-react';
import { askDoubt } from '../lib/api';

/**
 * Batch 2 — Doubt Button ("Samajh nahi aaya?").
 *
 * A small button placed under a chapter, key takeaway, or transcript line.
 * Clicking it calls POST /api/projects/{id}/doubt once and shows the
 * simple re-explanation in a dismissible inline box right where the button
 * is — the page never navigates and nothing else on the page changes.
 *
 * The root div stops click propagation, so the button is safe inside
 * clickable rows (chapter cards, transcript lines) that would otherwise
 * seek the video or open a detail view.
 */
interface DoubtButtonProps {
  projectId: string;
  /** The text the user did not understand (chapter, takeaway, transcript line). */
  text: string;
  timestampSeconds?: number;
  className?: string;
}

export const DoubtButton: React.FC<DoubtButtonProps> = ({
  projectId,
  text,
  timestampSeconds,
  className,
}) => {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [explanation, setExplanation] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleClick = async (e: React.MouseEvent) => {
    e.stopPropagation();
    // Toggle closed when an explanation is already showing.
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (explanation || loading) return;
    setLoading(true);
    setError(null);
    try {
      const res = await askDoubt(projectId, text, timestampSeconds);
      setExplanation(res.explanation || '');
    } catch (err: any) {
      setError(
        err?.message ||
          'Samajh nahi aaya wala explanation abhi nahi mil paya. Please try again in a moment.'
      );
    } finally {
      setLoading(false);
    }
  };

  const handleRetry = async (e: React.MouseEvent) => {
    e.stopPropagation();
    setLoading(true);
    setError(null);
    try {
      const res = await askDoubt(projectId, text, timestampSeconds);
      setExplanation(res.explanation || '');
    } catch (err: any) {
      setError(
        err?.message ||
          'Samajh nahi aaya wala explanation abhi nahi mil paya. Please try again in a moment.'
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className={className} onClick={(e) => e.stopPropagation()}>
      <button
        type="button"
        onClick={handleClick}
        aria-expanded={open}
        title="Samajh nahi aaya? Get a simple explanation"
        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-sm bg-white border border-neutral-300 text-[11px] font-mono text-neutral-600 hover:text-neutral-950 hover:border-neutral-950 hover:bg-neutral-50 transition-colors cursor-pointer"
      >
        <span className="inline-flex items-center justify-center w-3.5 h-3.5 rounded-full bg-neutral-950 text-white text-[9px] font-bold leading-none">
          ?
        </span>
        <span>Samajh nahi aaya?</span>
      </button>

      {open && (
        <div
          className="mt-2 p-3 rounded-sm bg-amber-50 border border-amber-200 text-left"
          role="status"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-amber-800 font-semibold">
              Simple explanation
            </span>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setOpen(false);
              }}
              aria-label="Dismiss explanation"
              className="shrink-0 p-0.5 rounded-sm text-neutral-500 hover:text-neutral-950 hover:bg-amber-100 transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
          {loading ? (
            <p className="text-xs text-neutral-600 font-mono flex items-center gap-2 mt-1.5">
              <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
              <span>Samjha rahi hun…</span>
            </p>
          ) : error ? (
            <div className="mt-1.5 space-y-2">
              <p className="text-xs text-rose-700 leading-relaxed">{error}</p>
              <button
                type="button"
                onClick={handleRetry}
                className="px-2.5 py-1 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-[11px] font-mono font-medium transition-colors cursor-pointer"
              >
                Try again
              </button>
            </div>
          ) : (
            <p className="text-xs text-neutral-800 leading-relaxed whitespace-pre-line mt-1.5">
              {explanation}
            </p>
          )}
        </div>
      )}
    </div>
  );
};

export default DoubtButton;
