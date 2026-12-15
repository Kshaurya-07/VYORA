import React, { useEffect, useState } from 'react';
import { Flashcard } from '../lib/types';
import { formatTimestamp } from './VideoPlayer';
import { ChevronLeft, ChevronRight, RotateCw, Trash2 } from 'lucide-react';

interface FlashcardsPanelProps {
  cards: Flashcard[];
  onDelete: (cardId: string) => void;
  onSeek?: (seconds: number) => void;
  /** Auto-preparation in progress — cards appear on their own. */
  isPreparing?: boolean;
}

/**
 * Flashcards view (Batch 2 feature 3: KEYS -> FLASHCARD).
 *
 * Flip-card deck: click/tap the card to flip front/back, previous/next
 * navigation with a "Card X of N" count, a delete button per card, and a
 * timestamp link that jumps the video to where the takeaway came from.
 */
export const FlashcardsPanel: React.FC<FlashcardsPanelProps> = ({
  cards,
  onDelete,
  onSeek,
  isPreparing,
}) => {
  const [index, setIndex] = useState(0);
  const [flipped, setFlipped] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  // Keep the index valid when cards are added/deleted from outside.
  useEffect(() => {
    setIndex((prev) => (cards.length === 0 ? 0 : Math.min(prev, cards.length - 1)));
  }, [cards.length]);
  useEffect(() => {
    setConfirmDelete(false);
  }, [index, cards.length]);

  if (cards.length === 0) {
    return (
      <div className="py-10 px-4 text-center space-y-2">
        <p className="text-sm font-semibold text-neutral-950">
          {isPreparing ? 'Preparing your flashcards…' : 'No flashcards yet'}
        </p>
        <p className="text-xs text-neutral-500">
          {isPreparing
            ? 'A flip card is being made from every key takeaway — they will appear here automatically.'
            : 'Tap ‘Make flashcard’ on any key takeaway to turn it into a flip card for revision.'}
        </p>
      </div>
    );
  }

  const card = cards[index];
  const goTo = (next: number) => {
    setIndex((next + cards.length) % cards.length);
    setFlipped(false);
  };

  return (
    <div
      className="space-y-4 outline-none"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') goTo(index - 1);
        if (e.key === 'ArrowRight') goTo(index + 1);
        if (e.key === ' ' || e.key === 'Enter') {
          e.preventDefault();
          setFlipped((f) => !f);
        }
      }}
    >
      <div className="flex items-center justify-between gap-3">
        <p className="text-xs font-mono text-neutral-500">
          Card {index + 1} of {cards.length}
        </p>
        <p className="text-[11px] font-mono text-neutral-400 hidden sm:block">
          Click the card (or press Space) to flip · ← → to move
        </p>
      </div>

      {/* Flip card — 3D transform, front/back faces */}
      <button
        type="button"
        onClick={() => setFlipped((f) => !f)}
        aria-label={flipped ? 'Show question side' : 'Show answer side'}
        className="block w-full text-left cursor-pointer [perspective:1200px]"
      >
        <div
          className="relative w-full min-h-[220px] transition-transform duration-500 ease-in-out"
          style={{
            transformStyle: 'preserve-3d',
            transform: flipped ? 'rotateY(180deg)' : 'rotateY(0deg)',
          }}
        >
          {/* Front — question/prompt */}
          <div
            className="absolute inset-0 flex flex-col justify-between gap-4 p-6 rounded-sm bg-neutral-950 text-white"
            style={{ backfaceVisibility: 'hidden', WebkitBackfaceVisibility: 'hidden' }}
          >
            <div className="space-y-3">
              <span className="text-[10px] font-mono uppercase tracking-wider text-white/60">
                Question
              </span>
              <p className="text-base font-semibold leading-snug">{card.front}</p>
            </div>
            <span className="flex items-center gap-1.5 text-[11px] font-mono text-white/60">
              <RotateCw className="w-3 h-3" />
              Tap to reveal the answer
            </span>
          </div>
          {/* Back — answer/explanation */}
          <div
            className="absolute inset-0 flex flex-col justify-between gap-4 p-6 rounded-sm bg-white border border-neutral-300"
            style={{
              backfaceVisibility: 'hidden',
              WebkitBackfaceVisibility: 'hidden',
              transform: 'rotateY(180deg)',
            }}
          >
            <div className="space-y-3">
              <span className="text-[10px] font-mono uppercase tracking-wider text-neutral-500">
                Answer
              </span>
              <p className="text-sm leading-relaxed text-neutral-800 whitespace-pre-line">
                {card.back}
              </p>
            </div>
            <span className="flex items-center gap-1.5 text-[11px] font-mono text-neutral-400">
              <RotateCw className="w-3 h-3" />
              Tap to see the question again
            </span>
          </div>
        </div>
      </button>

      {/* Source + navigation + delete */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          {typeof card.source_timestamp_seconds === 'number' && onSeek ? (
            <button
              type="button"
              onClick={() => onSeek(card.source_timestamp_seconds!)}
              title="Jump to where this takeaway was discussed"
              className="font-mono text-[11px] text-neutral-500 hover:text-neutral-950 hover:underline cursor-pointer"
            >
              From [{formatTimestamp(card.source_timestamp_seconds)}] — jump to this moment
            </button>
          ) : (
            <span className="font-mono text-[11px] text-neutral-400 truncate block max-w-xs">
              {card.source_text}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => goTo(index - 1)}
            aria-label="Previous card"
            className="flex items-center gap-1 px-3 py-1.5 rounded-sm bg-white border border-neutral-300 text-xs font-mono text-neutral-950 hover:border-neutral-950 transition-colors cursor-pointer"
          >
            <ChevronLeft className="w-3.5 h-3.5" />
            Prev
          </button>
          <button
            type="button"
            onClick={() => goTo(index + 1)}
            aria-label="Next card"
            className="flex items-center gap-1 px-3 py-1.5 rounded-sm bg-white border border-neutral-300 text-xs font-mono text-neutral-950 hover:border-neutral-950 transition-colors cursor-pointer"
          >
            Next
            <ChevronRight className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => {
              if (confirmDelete) {
                onDelete(card.id);
                setConfirmDelete(false);
              } else {
                setConfirmDelete(true);
                window.setTimeout(() => setConfirmDelete(false), 2500);
              }
            }}
            aria-label={confirmDelete ? 'Confirm delete this card' : 'Delete this card'}
            className={`flex items-center gap-1 px-3 py-1.5 rounded-sm border text-xs font-mono transition-colors cursor-pointer ${
              confirmDelete
                ? 'bg-red-600 border-red-600 text-white'
                : 'bg-white border-neutral-300 text-neutral-600 hover:border-red-500 hover:text-red-600'
            }`}
          >
            <Trash2 className="w-3.5 h-3.5" />
            {confirmDelete ? 'Sure?' : 'Delete'}
          </button>
        </div>
      </div>
    </div>
  );
};
