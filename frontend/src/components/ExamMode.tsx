import React, { useEffect, useState } from 'react';
import { ExamQuestion } from '../lib/types';
import { formatTimestamp } from './VideoPlayer';

interface ExamModeProps {
  questions?: ExamQuestion[];
  questionsLanguage?: string;
  languageLabel?: string;
  isGenerating: boolean;
  /** Auto-preparation in progress — questions appear on their own. */
  isPreparing?: boolean;
  preparationFailed?: boolean;
  onRetryPreparation?: () => void;
  error: string | null;
  onGenerate: () => void;
  /** Seek the video to where this question's topic is discussed. */
  onSeek: (question: ExamQuestion) => void;
}

/**
 * Exam Mode — likely exam questions from the lecture, in practice mode:
 * answers stay hidden behind a per-question "Show answer" tap, with a
 * "Show all answers" toggle. Each question shows its likely marks weight
 * and the chapter it comes from; tapping the chapter/timestamp seeks the
 * video to that part of the lecture.
 */
export const ExamMode: React.FC<ExamModeProps> = ({
  questions,
  questionsLanguage,
  languageLabel,
  isGenerating,
  isPreparing,
  preparationFailed,
  onRetryPreparation,
  error,
  onGenerate,
  onSeek,
}) => {
  // Which answers are currently revealed (per-question practice mode).
  const [revealed, setRevealed] = useState<Set<number>>(new Set());
  const [showAll, setShowAll] = useState(false);

  // A fresh set of questions starts hidden again.
  useEffect(() => {
    setRevealed(new Set());
    setShowAll(false);
  }, [questions]);

  const toggleOne = (idx: number) => {
    setRevealed((prev) => {
      const next = new Set(prev);
      if (next.has(idx)) next.delete(idx);
      else next.add(idx);
      return next;
    });
  };

  const toggleAll = () => {
    setShowAll((prev) => {
      const next = !prev;
      if (next && questions) setRevealed(new Set(questions.map((_, i) => i)));
      else setRevealed(new Set());
      return next;
    });
  };

  const hasQuestions = Boolean(questions && questions.length > 0);
  const totalMarks = (questions || []).reduce((sum, q) => sum + (q.marks || 0), 0);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="rounded-sm bg-neutral-950 text-white p-5 space-y-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-base font-semibold">Exam Mode</h3>
            <p className="text-xs text-neutral-400 mt-1">
              {hasQuestions
                ? `${questions!.length} likely exam questions from this lecture — answers stay hidden until you tap. Try answering first, then check.`
                : 'Likely exam questions from this lecture, with marks weight and the chapter each one comes from.'}
            </p>
          </div>
          {hasQuestions && (
            <span className="shrink-0 px-2 py-1 rounded-sm bg-white/10 text-[11px] font-mono">
              {totalMarks} marks total
            </span>
          )}
        </div>

        {hasQuestions && (
          <div className="flex flex-wrap items-center gap-2">
            {languageLabel && questionsLanguage && (
              <span className="text-[11px] font-mono text-neutral-400">
                in {languageLabel}
              </span>
            )}
            <button
              type="button"
              onClick={toggleAll}
              className="ml-auto px-3 py-1.5 rounded-sm bg-white text-neutral-950 text-xs font-medium hover:bg-neutral-200 transition-colors cursor-pointer"
            >
              {showAll ? 'Hide all answers' : 'Show all answers'}
            </button>
            <button
              type="button"
              onClick={onGenerate}
              disabled={isGenerating}
              className="px-3 py-1.5 rounded-sm border border-white/30 text-xs font-medium text-white hover:border-white disabled:opacity-50 transition-colors cursor-pointer"
            >
              {isGenerating ? 'Regenerating…' : 'Regenerate'}
            </button>
          </div>
        )}

        {!hasQuestions && !preparationFailed && (
          <p className="text-xs text-neutral-300 font-mono flex items-center gap-2">
            <span className="w-1.5 h-1.5 rounded-full bg-white animate-pulse" />
            <span>Preparing your exam questions — they will appear here automatically.</span>
          </p>
        )}

        {!hasQuestions && preparationFailed && (
          <div className="space-y-2">
            <p className="text-xs text-neutral-300">
              Exam questions could not be prepared automatically.
            </p>
            <button
              type="button"
              onClick={onRetryPreparation}
              className="px-4 py-2 rounded-sm bg-white text-neutral-950 text-sm font-medium hover:bg-neutral-200 transition-colors cursor-pointer"
            >
              Retry preparation
            </button>
          </div>
        )}

        {error && (
          <p className="text-xs text-rose-300 font-mono">{error}</p>
        )}
      </div>

      {/* Loading state */}
      {(isGenerating || isPreparing) && !hasQuestions && !preparationFailed && (
        <div className="rounded-sm border border-neutral-300 bg-white p-5 text-sm text-neutral-500">
          Picking the most likely exam questions from this lecture…
        </div>
      )}

      {/* Questions */}
      {hasQuestions &&
        questions!.map((q, i) => {
          const isRevealed = revealed.has(i);
          const seekable = q.timestamp_seconds != null || Boolean(q.chapter);
          return (
            <div
              key={i}
              className="rounded-sm border border-neutral-300 bg-white p-4 space-y-3"
            >
              <div className="flex items-start justify-between gap-3">
                <p className="text-sm font-medium text-neutral-950 leading-relaxed">
                  <span className="font-mono text-neutral-400 mr-2">Q{i + 1}.</span>
                  {q.question}
                </p>
                <span className="shrink-0 px-2 py-0.5 rounded-sm bg-neutral-950 text-white text-[11px] font-mono font-medium">
                  {q.marks} marks
                </span>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {q.chapter && (
                  <button
                    type="button"
                    onClick={() => onSeek(q)}
                    disabled={!seekable}
                    title={seekable ? 'Jump to this part of the video' : undefined}
                    className="px-2 py-1 rounded-sm bg-neutral-100 border border-neutral-300 text-[11px] font-mono text-neutral-700 hover:border-neutral-950 hover:text-neutral-950 disabled:opacity-50 transition-colors cursor-pointer"
                  >
                    {q.chapter}
                    {q.timestamp_seconds != null && (
                      <span className="text-neutral-500"> · {formatTimestamp(q.timestamp_seconds)}</span>
                    )}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => toggleOne(i)}
                  className="ml-auto px-3 py-1 rounded-sm border border-neutral-300 text-xs font-medium text-neutral-950 hover:border-neutral-950 transition-colors cursor-pointer"
                >
                  {isRevealed ? 'Hide answer' : 'Show answer'}
                </button>
              </div>

              {isRevealed && (
                <p className="text-sm text-neutral-700 bg-neutral-50 border border-neutral-200 rounded-sm px-3 py-2 leading-relaxed">
                  <span className="font-mono text-[11px] text-neutral-500 mr-2">ANSWER</span>
                  {q.answer}
                </p>
              )}
            </div>
          );
        })}
    </div>
  );
};
