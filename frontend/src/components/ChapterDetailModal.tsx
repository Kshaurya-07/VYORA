import React, { useEffect, useState } from 'react';
import { Chapter, KeyTakeaway, QuizQuestion, TranscriptSegment } from '../lib/types';
import { formatTimestamp } from './VideoPlayer';
import { DoubtButton } from './DoubtButton';
import { Play, X, ListChecks, BookOpen } from 'lucide-react';

/* ------------------------------------------------------------------ */
/* Shared helpers                                                      */
/* ------------------------------------------------------------------ */

function useMountedTransition() {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const id = requestAnimationFrame(() => setVisible(true));
    return () => cancelAnimationFrame(id);
  }, []);
  return visible;
}

function useEscapeToClose(onClose: () => void) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
}

function useBodyScrollLock() {
  useEffect(() => {
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = prev;
    };
  }, []);
}

/* ------------------------------------------------------------------ */
/* Chapter Detail — slide-over panel                                   */
/* ------------------------------------------------------------------ */

interface ChapterDetailModalProps {
  chapter: Chapter;
  index: number;
  totalChapters: number;
  transcript: TranscriptSegment[];
  chapterQuestions: QuizQuestion[];
  quizLoading: boolean;
  hasQuiz: boolean;
  /** Project id — when provided, a "Samajh nahi aaya?" button is shown. */
  projectId?: string;
  onSeek: (seconds: number) => void;
  onClose: () => void;
  onGoToQuiz: () => void;
}

export const ChapterDetailModal: React.FC<ChapterDetailModalProps> = ({
  chapter,
  index,
  totalChapters,
  transcript,
  chapterQuestions,
  quizLoading,
  hasQuiz,
  projectId,
  onSeek,
  onClose,
  onGoToQuiz,
}) => {
  const visible = useMountedTransition();
  useEscapeToClose(onClose);
  useBodyScrollLock();

  const jumpToChapter = () => {
    onSeek(chapter.start_time);
    onClose();
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label={`Chapter ${index + 1}: ${chapter.title}`}>
      {/* Backdrop — plain dim, no blur (120Hz guardrail) */}
      <button
        type="button"
        aria-label="Close chapter detail"
        onClick={onClose}
        className={`absolute inset-0 bg-black/40 transition-opacity duration-300 ${
          visible ? 'opacity-100' : 'opacity-0'
        }`}
      />
      {/* Slide-over panel — transform-only animation */}
      <div
        className={`relative w-full max-w-xl h-full ml-auto bg-white border-l border-neutral-300 shadow-xl flex flex-col transition-transform duration-300 ease-out ${
          visible ? 'translate-x-0' : 'translate-x-full'
        }`}
      >
        {/* Header */}
        <div className="p-5 border-b border-neutral-200 space-y-3">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <span className="text-[10px] font-mono text-neutral-400">
                CHAPTER {String(index + 1).padStart(2, '0')} / {String(totalChapters).padStart(2, '0')}
              </span>
              <h3 className="text-base font-bold text-neutral-950 leading-snug mt-0.5">{chapter.title}</h3>
              <p className="text-[11px] font-mono text-neutral-500 mt-1">
                {chapter.start_time_formatted || formatTimestamp(chapter.start_time)}
                {' — '}
                {chapter.end_time_formatted || formatTimestamp(chapter.end_time)}
              </p>
            </div>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close"
              className="shrink-0 p-1.5 rounded-sm border border-neutral-300 text-neutral-600 hover:text-neutral-950 hover:border-neutral-950 hover:bg-neutral-100 transition-colors cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
          <button
            type="button"
            onClick={jumpToChapter}
            className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-sm bg-neutral-950 hover:bg-neutral-800 text-white text-xs font-mono font-medium transition-colors cursor-pointer"
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            <span>Jump to chapter [{chapter.start_time_formatted || formatTimestamp(chapter.start_time)}]</span>
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-6">
          {/* Summary */}
          <section className="space-y-1.5">
            <h4 className="text-[11px] font-mono font-semibold text-neutral-950 uppercase tracking-wider">
              Summary
            </h4>
            <p className="text-xs text-neutral-600 leading-relaxed whitespace-pre-line">{chapter.summary}</p>
            {projectId && (
              <DoubtButton
                projectId={projectId}
                text={`${chapter.title}: ${chapter.summary}`}
                timestampSeconds={chapter.start_time}
                className="mt-2"
              />
            )}
          </section>

          {/* Key moments */}
          {chapter.key_moments && chapter.key_moments.length > 0 && (
            <section className="space-y-2">
              <h4 className="text-[11px] font-mono font-semibold text-neutral-950 uppercase tracking-wider">
                Key moments
              </h4>
              <div className="flex flex-wrap gap-2">
                {chapter.key_moments.map((km, i) => (
                  <span
                    key={i}
                    className="bg-neutral-50 px-2 py-1 rounded-sm border border-neutral-200 text-[11px] font-mono text-neutral-600"
                  >
                    • {km}
                  </span>
                ))}
              </div>
            </section>
          )}

          {/* Transcript lines for this chapter — click to seek */}
          <section className="space-y-2">
            <h4 className="text-[11px] font-mono font-semibold text-neutral-950 uppercase tracking-wider">
              What was said ({transcript.length})
            </h4>
            {transcript.length === 0 ? (
              <p className="text-xs text-neutral-400 font-mono">No transcript lines in this chapter.</p>
            ) : (
              <div className="space-y-1.5">
                {transcript.map((t, i) => (
                  <button
                    key={i}
                    type="button"
                    onClick={() => {
                      onSeek(t.start_time);
                      onClose();
                    }}
                    title="Click to jump to this moment"
                    className="w-full text-left p-2.5 rounded-sm border border-neutral-200 bg-white hover:border-neutral-950 hover:bg-neutral-50 transition-colors cursor-pointer group"
                  >
                    <span className="text-[10px] font-mono text-neutral-500 group-hover:text-neutral-950">
                      [{t.start_time_formatted || formatTimestamp(t.start_time)}]
                      {t.speaker ? ` · ${t.speaker}` : ''}
                    </span>
                    <span className="block text-xs text-neutral-700 leading-relaxed mt-0.5">{t.text}</span>
                  </button>
                ))}
              </div>
            )}
          </section>

          {/* Quiz questions from this chapter */}
          <section className="space-y-2">
            <h4 className="text-[11px] font-mono font-semibold text-neutral-950 uppercase tracking-wider flex items-center gap-1.5">
              <ListChecks className="w-3.5 h-3.5" />
              Quiz questions from this chapter
            </h4>
            {quizLoading ? (
              <p className="text-xs text-neutral-500 font-mono flex items-center gap-2">
                <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
                <span>Loading quiz…</span>
              </p>
            ) : !hasQuiz ? (
              <div className="p-3 rounded-sm bg-neutral-50 border border-neutral-200 space-y-2">
                <p className="text-xs text-neutral-600 leading-relaxed">
                  No quiz generated for this video yet.
                </p>
                <button
                  type="button"
                  onClick={onGoToQuiz}
                  className="px-3 py-1.5 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-[11px] font-mono font-medium transition-colors cursor-pointer"
                >
                  Open Quiz tab to generate one
                </button>
              </div>
            ) : chapterQuestions.length === 0 ? (
              <div className="p-3 rounded-sm bg-neutral-50 border border-neutral-200 space-y-2">
                <p className="text-xs text-neutral-600 leading-relaxed">
                  No quiz questions fall inside this chapter.
                </p>
                <button
                  type="button"
                  onClick={onGoToQuiz}
                  className="px-3 py-1.5 rounded-sm bg-white border border-neutral-300 text-neutral-950 hover:border-neutral-950 text-[11px] font-mono font-medium transition-colors cursor-pointer"
                >
                  View full quiz
                </button>
              </div>
            ) : (
              <div className="space-y-2">
                {chapterQuestions.map((q, i) => (
                  <div key={i} className="p-3 rounded-sm border border-neutral-200 bg-white space-y-1.5">
                    <p className="text-xs font-bold text-neutral-950 leading-relaxed">
                      <span className="font-mono text-neutral-400 mr-2">Q{i + 1}</span>
                      {q.question}
                    </p>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => {
                          onSeek(q.timestamp.seconds);
                          onClose();
                        }}
                        className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-white hover:bg-neutral-100 border border-neutral-300 text-[10px] font-mono text-neutral-900 transition-colors cursor-pointer"
                      >
                        <Play className="w-2.5 h-2.5 fill-current text-neutral-950" />
                        <span>[{q.timestamp.formatted || formatTimestamp(q.timestamp.seconds)}]</span>
                      </button>
                      <button
                        type="button"
                        onClick={onGoToQuiz}
                        className="text-[10px] font-mono text-neutral-500 hover:text-neutral-950 hover:underline cursor-pointer"
                      >
                        Try in Quiz tab →
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
};

/* ------------------------------------------------------------------ */
/* Takeaway Context — small centered panel                             */
/* ------------------------------------------------------------------ */

export interface TakeawayChapterRef {
  title: string;
  index: number;
  start_time: number;
  start_time_formatted: string;
}

interface TakeawayContextModalProps {
  takeaway: KeyTakeaway;
  chapter: TakeawayChapterRef | null;
  onSeek: (seconds: number) => void;
  onClose: () => void;
  onOpenChapter: (index: number) => void;
}

export const TakeawayContextModal: React.FC<TakeawayContextModalProps> = ({
  takeaway,
  chapter,
  onSeek,
  onClose,
  onOpenChapter,
}) => {
  const visible = useMountedTransition();
  useEscapeToClose(onClose);
  useBodyScrollLock();

  const hasTimestamp = typeof takeaway.timestamp_seconds === 'number';
  const isMustRemember = takeaway.priority === 'must-remember';

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Takeaway context"
    >
      <button
        type="button"
        aria-label="Close takeaway context"
        onClick={onClose}
        className={`absolute inset-0 bg-black/40 transition-opacity duration-300 ${
          visible ? 'opacity-100' : 'opacity-0'
        }`}
      />
      <div
        className={`relative w-full max-w-md bg-white border border-neutral-300 rounded-sm shadow-xl p-5 space-y-4 transition-all duration-200 ease-out ${
          visible ? 'opacity-100 scale-100' : 'opacity-0 scale-95'
        }`}
      >
        <div className="flex items-start justify-between gap-3">
          <span className="text-[10px] font-mono uppercase tracking-widest text-neutral-500">
            Key takeaway
          </span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="shrink-0 p-1 rounded-sm border border-neutral-300 text-neutral-600 hover:text-neutral-950 hover:border-neutral-950 hover:bg-neutral-100 transition-colors cursor-pointer"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>

        <div className="space-y-2">
          {takeaway.priority && (
            <span
              className={`inline-block px-1.5 py-px rounded-sm text-[9px] font-mono uppercase tracking-wide border ${
                isMustRemember
                  ? 'bg-neutral-950 text-white border-neutral-950'
                  : 'bg-white text-neutral-600 border-neutral-300'
              }`}
            >
              {isMustRemember ? 'Must-remember' : 'Good-to-know'}
            </span>
          )}
          <p className="text-sm font-bold text-neutral-950 leading-relaxed">{takeaway.text}</p>
        </div>

        <div className="pt-3 border-t border-neutral-200 space-y-2 text-xs">
          <div className="flex items-center gap-2 text-neutral-600">
            <BookOpen className="w-3.5 h-3.5 shrink-0 text-neutral-400" />
            {chapter ? (
              <span>
                From chapter{' '}
                <span className="font-semibold text-neutral-950">
                  {String(chapter.index + 1).padStart(2, '0')} · {chapter.title}
                </span>
              </span>
            ) : (
              <span className="text-neutral-400">No chapter linked to this takeaway.</span>
            )}
          </div>
          {hasTimestamp && (
            <p className="font-mono text-neutral-500 pl-[22px]">
              Timestamp: [{formatTimestamp(takeaway.timestamp_seconds!)}]
            </p>
          )}
        </div>

        <div className="flex flex-wrap gap-2 pt-1">
          {hasTimestamp && (
            <button
              type="button"
              onClick={() => {
                onSeek(takeaway.timestamp_seconds!);
                onClose();
              }}
              className="flex items-center gap-1.5 px-3 py-2 rounded-sm bg-neutral-950 hover:bg-neutral-800 text-white text-xs font-mono font-medium transition-colors cursor-pointer"
            >
              <Play className="w-3 h-3 fill-current" />
              <span>Jump to moment</span>
            </button>
          )}
          {chapter && (
            <button
              type="button"
              onClick={() => onOpenChapter(chapter.index)}
              className="px-3 py-2 rounded-sm bg-white border border-neutral-300 text-neutral-950 hover:border-neutral-950 hover:bg-neutral-50 text-xs font-mono font-medium transition-colors cursor-pointer"
            >
              Open chapter →
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
