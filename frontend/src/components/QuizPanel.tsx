import React, { useState, useEffect } from 'react';
import { Quiz, QuizQuestion } from '../lib/types';
import { fetchQuiz, generateQuiz } from '../lib/api';
import { formatTimestamp } from './VideoPlayer';
import {
  ListChecks,
  Play,
  RefreshCw,
  CheckCircle,
  AlertCircle,
  RotateCcw,
} from 'lucide-react';

interface QuizPanelProps {
  fileId: string;
  hasApiKey: boolean;
  onSeek: (seconds: number) => void;
  onOpenSettings: () => void;
}

const QUESTION_COUNTS = [5, 8, 10];
const OPTION_LETTERS = ['A', 'B', 'C', 'D'];

function scoreMessage(score: number, total: number): string {
  if (total === 0) return '';
  const pct = score / total;
  if (pct >= 0.8) return 'Excellent — you have this down.';
  if (pct >= 0.6) return 'Good — review the moments below to close the gaps.';
  return 'Review the video at the cited timestamps and try again.';
}

export const QuizPanel: React.FC<QuizPanelProps> = ({
  fileId,
  hasApiKey,
  onSeek,
  onOpenSettings,
}) => {
  const [quiz, setQuiz] = useState<Quiz | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isGenerating, setIsGenerating] = useState(false);
  const [error, setError] = useState('');
  const [numQuestions, setNumQuestions] = useState(8);
  const [answers, setAnswers] = useState<Record<number, number>>({});
  const [submitted, setSubmitted] = useState(false);

  // The demo project is frontend-only seed data; it has no backend
  // record, so no quiz can be generated for it.
  const isDemo = fileId === 'demo_presentation';

  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);
    setError('');
    setQuiz(null);
    setAnswers({});
    setSubmitted(false);
    if (isDemo) {
      setIsLoading(false);
      return;
    }
    // The quiz is auto-prepared in the background after processing (and
    // backfilled on project open) — poll until the stored quiz appears.
    let timer: number | undefined;
    let polls = 0;
    const load = () => {
      fetchQuiz(fileId)
        .then((q) => {
          if (cancelled) return;
          if (q) {
            setQuiz(q);
            setIsLoading(false);
          } else if (polls < 60) {
            polls += 1;
            setIsLoading(false);
            timer = window.setTimeout(load, 4000);
          } else {
            setIsLoading(false);
          }
        })
        .catch((err: any) => {
          if (!cancelled) {
            setError(err.message || 'Failed to load quiz.');
            setIsLoading(false);
          }
        });
    };
    load();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [fileId, isDemo]);

  const handleGenerate = async () => {
    if (!hasApiKey) {
      onOpenSettings();
      return;
    }
    setIsGenerating(true);
    setError('');
    try {
      const q = await generateQuiz(fileId, numQuestions);
      setQuiz(q);
      setAnswers({});
      setSubmitted(false);
    } catch (err: any) {
      setError(err.message || 'Quiz generation failed. Check the Gemini API key.');
    } finally {
      setIsGenerating(false);
    }
  };

  const handleSelect = (qIdx: number, optIdx: number) => {
    if (submitted) return;
    setAnswers((prev) => ({ ...prev, [qIdx]: optIdx }));
  };

  const handleSubmit = () => {
    if (!quiz) return;
    setSubmitted(true);
  };

  const handleRetake = () => {
    setAnswers({});
    setSubmitted(false);
  };

  const score = quiz
    ? quiz.questions.reduce(
        (acc, q, idx) => acc + (answers[idx] === q.correct_answer_index ? 1 : 0),
        0
      )
    : 0;
  const total = quiz ? quiz.questions.length : 0;
  const answeredCount = Object.keys(answers).length;

  if (isDemo) {
    return (
      <div className="p-4 rounded-sm bg-neutral-50 border border-neutral-200 text-xs text-neutral-600 leading-relaxed font-mono">
        <span className="font-semibold text-neutral-950">Quiz is not available for the demo project.</span>
        <br />
        Open one of your own processed projects from the Knowledge Vault to
        get a revision quiz from its transcript.
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className="p-3 rounded-sm bg-neutral-50 border border-neutral-200 text-xs text-neutral-500 flex items-center gap-2 font-mono">
        <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
        <span>Loading quiz...</span>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Header: title + generate controls */}
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-neutral-200">
        <div>
          <span className="text-xs font-mono font-semibold text-neutral-950 flex items-center gap-2">
            <ListChecks className="w-4 h-4" />
            REVISION QUIZ
          </span>
          <p className="text-[11px] text-neutral-500 font-mono mt-1">
            {quiz
              ? `${quiz.question_count} questions from this recording${
                  quiz.model ? ` · ${quiz.model}` : ''
                }`
              : 'Your multiple-choice quiz is being prepared from this recording.'}
          </p>
        </div>

        {quiz && (
        <div className="flex items-center gap-2">
          <div className="flex items-center rounded-sm border border-neutral-300 overflow-hidden">
            {QUESTION_COUNTS.map((n) => (
              <button
                key={n}
                type="button"
                onClick={() => setNumQuestions(n)}
                className={`px-2.5 py-1.5 text-[11px] font-mono transition-colors ${
                  numQuestions === n
                    ? 'bg-neutral-950 text-white font-medium'
                    : 'bg-white text-neutral-600 hover:bg-neutral-100'
                }`}
              >
                {n} Qs
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={handleGenerate}
            disabled={isGenerating}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-sm bg-neutral-950 hover:bg-neutral-800 text-white text-xs font-mono font-medium disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${isGenerating ? 'animate-spin' : ''}`} />
            <span>Regenerate</span>
          </button>
        </div>
        )}
      </div>

      {isGenerating && (
        <div className="p-3 rounded-sm bg-neutral-50 border border-neutral-200 text-xs text-neutral-500 flex items-center gap-2 font-mono">
          <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
          <span>Generating quiz from transcript &amp; chapters — this takes 10–30 seconds...</span>
        </div>
      )}

      {error && (
        <div className="p-3 rounded-sm bg-red-50 border border-red-200 text-xs text-red-800 flex items-start gap-2 font-mono">
          <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {!quiz && !isGenerating && !error && (
        <p className="text-xs text-neutral-500 text-center py-8 font-mono flex items-center justify-center gap-2">
          <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
          <span>Preparing your quiz — questions will appear here automatically.</span>
        </p>
      )}

      {quiz && (
        <>
          {/* Score banner (after submit) */}
          {submitted && (
            <div className="p-4 rounded-sm bg-neutral-950 text-white flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="text-sm font-bold font-sans">
                  Score: {score} / {total}
                  <span className="text-neutral-400 font-mono text-xs ml-2">
                    ({total > 0 ? Math.round((score / total) * 100) : 0}%)
                  </span>
                </div>
                <p className="text-[11px] text-neutral-300 font-mono mt-0.5">
                  {scoreMessage(score, total)}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleRetake}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-sm bg-white text-neutral-950 hover:bg-neutral-100 text-xs font-mono font-medium transition-colors"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  <span>Retake</span>
                </button>
                <button
                  type="button"
                  onClick={handleGenerate}
                  disabled={isGenerating}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-sm border border-neutral-600 text-white hover:bg-neutral-800 text-xs font-mono font-medium disabled:opacity-50 transition-colors"
                >
                  <RefreshCw className="w-3.5 h-3.5" />
                  <span>New Quiz</span>
                </button>
              </div>
            </div>
          )}

          {/* Questions */}
          <div className="space-y-4">
            {quiz.questions.map((q: QuizQuestion, qIdx: number) => {
              const selected = answers[qIdx];
              const isCorrect = submitted && selected === q.correct_answer_index;
              return (
                <div
                  key={qIdx}
                  className={`p-4 rounded-sm border space-y-3 ${
                    submitted
                      ? isCorrect
                        ? 'border-emerald-600 bg-emerald-50/40'
                        : 'border-neutral-300 bg-white'
                      : 'border-neutral-200 bg-white'
                  }`}
                >
                  <div className="flex items-start justify-between gap-3">
                    <p className="text-xs font-bold text-neutral-950 leading-relaxed">
                      <span className="font-mono text-neutral-400 mr-2">
                        Q{String(qIdx + 1).padStart(2, '0')}
                      </span>
                      {q.question}
                    </p>
                    {submitted && (
                      <span
                        className={`shrink-0 text-[10px] font-mono font-semibold px-2 py-0.5 rounded-sm border ${
                          isCorrect
                            ? 'bg-emerald-600 text-white border-emerald-600'
                            : 'bg-red-50 text-red-700 border-red-300'
                        }`}
                      >
                        {isCorrect ? 'CORRECT' : 'WRONG'}
                      </span>
                    )}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {q.options.map((opt, optIdx) => {
                      const isSelected = selected === optIdx;
                      const isRightAnswer = optIdx === q.correct_answer_index;
                      let cls = 'border-neutral-200 bg-white hover:border-neutral-950 hover:bg-neutral-50';
                      if (submitted) {
                        if (isRightAnswer) {
                          cls = 'border-emerald-600 bg-emerald-50 text-emerald-900 font-medium';
                        } else if (isSelected) {
                          cls = 'border-red-400 bg-red-50 text-red-800';
                        } else {
                          cls = 'border-neutral-200 bg-white opacity-60';
                        }
                      } else if (isSelected) {
                        cls = 'border-neutral-950 bg-neutral-950 text-white font-medium';
                      }
                      return (
                        <button
                          key={optIdx}
                          type="button"
                          onClick={() => handleSelect(qIdx, optIdx)}
                          disabled={submitted}
                          className={`flex items-start gap-2 p-2.5 rounded-sm border text-left text-xs leading-relaxed transition-colors cursor-pointer ${cls}`}
                        >
                          <span className="font-mono font-bold shrink-0">
                            {OPTION_LETTERS[optIdx]}.
                          </span>
                          <span>{opt}</span>
                          {submitted && isRightAnswer && (
                            <CheckCircle className="w-3.5 h-3.5 shrink-0 ml-auto text-emerald-600" />
                          )}
                        </button>
                      );
                    })}
                  </div>

                  {/* Explanation + timestamp (after submit) */}
                  {submitted && (
                    <div className="pt-2 border-t border-neutral-200 space-y-2">
                      {q.explanation && (
                        <p className="text-[11px] text-neutral-600 leading-relaxed">
                          <span className="font-mono font-semibold text-neutral-950">
                            Why:{' '}
                          </span>
                          {q.explanation}
                        </p>
                      )}
                      <button
                        type="button"
                        onClick={() => onSeek(q.timestamp.seconds)}
                        className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-white hover:bg-neutral-100 border border-neutral-300 text-[10px] font-mono text-neutral-900 transition-colors"
                      >
                        <Play className="w-2.5 h-2.5 fill-current text-neutral-950" />
                        <span>
                          [{q.timestamp.formatted || formatTimestamp(q.timestamp.seconds)}]
                          {q.timestamp.context ? ` ${q.timestamp.context}` : ''}
                        </span>
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {/* Submit */}
          {!submitted && (
            <button
              type="button"
              onClick={handleSubmit}
              disabled={answeredCount === 0}
              className="w-full py-2.5 rounded-sm bg-neutral-950 hover:bg-neutral-800 text-white text-xs font-mono font-medium disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            >
              Submit answers ({answeredCount}/{total} answered)
            </button>
          )}
        </>
      )}
    </div>
  );
};

export default QuizPanel;
