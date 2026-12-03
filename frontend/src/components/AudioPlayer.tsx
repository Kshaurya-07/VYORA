import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Pause, Play, Square, Volume2 } from 'lucide-react';
import { getSummaryLanguage } from './LanguagePicker';

/**
 * Batch 3 feature 1 — Audio summary (frontend-only, no backend).
 *
 * Reads text aloud with the browser's built-in SpeechSynthesis API, so
 * nothing is recorded, uploaded, or stored — no audio files, no API calls.
 * If the browser has no speechSynthesis support, this renders nothing at
 * all (the Listen button is hidden entirely).
 *
 * Language-aware: the summary language code (global `vyora-summary-language`
 * setting, same convention as Batch 1/2) is mapped to a BCP-47 tag and the
 * best matching installed voice is picked when one exists, else the
 * browser default voice is used.
 *
 * Speech is cancelled on unmount and whenever the text changes, and a
 * synthesis error shows a small inline message instead of failing loudly.
 * Sentence highlighting is intentionally skipped (Batch 3 scope decision).
 */

/** Summary-language code -> BCP-47 tag used for voice selection. */
export const SUMMARY_LANGUAGE_TO_BCP47: Record<string, string> = {
  en: 'en-IN',
  hinglish: 'hi-IN',
  hi: 'hi-IN',
  bn: 'bn-IN',
  ta: 'ta-IN',
  te: 'te-IN',
  mr: 'mr-IN',
  kn: 'kn-IN',
  ml: 'ml-IN',
  pa: 'pa-IN',
  gu: 'gu-IN',
  ur: 'ur-PK',
  or: 'or-IN',
  as: 'as-IN',
};

/** Map a summary-language code to its BCP-47 tag; unknown codes fall back to en-IN. */
export function bcp47ForSummaryLanguage(code?: string): string {
  if (code && SUMMARY_LANGUAGE_TO_BCP47[code]) return SUMMARY_LANGUAGE_TO_BCP47[code];
  return 'en-IN';
}

/**
 * Pick the best installed voice for a BCP-47 tag: exact match first, then
 * any voice whose language shares the base language (e.g. 'hi' for 'hi-IN'),
 * else null (caller falls back to the browser default voice).
 */
export function pickVoice(
  voices: SpeechSynthesisVoice[],
  bcp47: string
): SpeechSynthesisVoice | null {
  if (voices.length === 0) return null;
  const tag = bcp47.toLowerCase();
  const exact = voices.find((v) => v.lang.toLowerCase() === tag);
  if (exact) return exact;
  const base = tag.split('-')[0];
  return voices.find((v) => v.lang.toLowerCase().startsWith(base)) || null;
}

const SPEEDS = [0.75, 1, 1.25, 1.5];

type SpeechStatus = 'idle' | 'playing' | 'paused';

interface AudioPlayerProps {
  /** Plain text to read aloud. Empty/blank text renders nothing. */
  text: string;
  /** Button label. Defaults to "Listen". */
  label?: string;
  /**
   * Summary-language code (e.g. 'hi', 'hinglish'). Defaults to the global
   * summary-language setting from localStorage.
   */
  languageCode?: string;
  /** 'dark' matches dark cards (e.g. the exam-note panel). Defaults to 'light'. */
  variant?: 'light' | 'dark';
  className?: string;
}

export const AudioPlayer: React.FC<AudioPlayerProps> = ({
  text,
  label = 'Listen',
  languageCode,
  variant = 'light',
  className,
}) => {
  const [supported] = useState<boolean>(
    () => typeof window !== 'undefined' && 'speechSynthesis' in window
  );
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [status, setStatus] = useState<SpeechStatus>('idle');
  const [rate, setRate] = useState<number>(1);
  const [error, setError] = useState<string | null>(null);

  // Mirror of status for the keep-alive watchdog (avoids stale closures).
  const statusRef = useRef<SpeechStatus>('idle');
  statusRef.current = status;

  const langCode = languageCode ?? getSummaryLanguage();
  const bcp47 = bcp47ForSummaryLanguage(langCode);
  const cleanText = text.trim();

  // Load voices — Chrome populates them asynchronously, so listen for
  // voiceschanged as well as reading whatever is available right away.
  // The list is used at speak time to pick the language-matching voice.
  useEffect(() => {
    if (!supported) return;
    const synth = window.speechSynthesis;
    const loadVoices = () => {
      const loaded = synth.getVoices();
      if (loaded.length > 0) setVoices(loaded);
    };
    loadVoices();
    synth.addEventListener('voiceschanged', loadVoices);
    return () => synth.removeEventListener('voiceschanged', loadVoices);
  }, [supported]);

  // Cancel any speech when this component unmounts.
  useEffect(() => {
    if (!supported) return;
    return () => {
      window.speechSynthesis.cancel();
    };
  }, [supported]);

  // Stop speaking when the text or language changes — the parent also
  // remounts us via `key` on those changes; this is the safety net.
  useEffect(() => {
    if (!supported) return;
    window.speechSynthesis.cancel();
    setStatus('idle');
    setError(null);
  }, [cleanText, bcp47, supported]);

  // Chrome quirk: long utterances can silently pause after ~15s. If we are
  // supposed to be playing but the engine reports paused, nudge it back.
  // (Only fires while status is 'playing', never after an intentional pause.)
  useEffect(() => {
    if (!supported) return;
    const id = window.setInterval(() => {
      const synth = window.speechSynthesis;
      if (statusRef.current === 'playing' && synth.paused) {
        synth.resume();
      }
    }, 10000);
    return () => window.clearInterval(id);
  }, [supported]);

  const speak = useCallback(
    (speakRate: number) => {
      if (!supported || !cleanText) return;
      const synth = window.speechSynthesis;
      synth.cancel();
      setError(null);

      const utterance = new SpeechSynthesisUtterance(cleanText);
      utterance.lang = bcp47;
      utterance.rate = speakRate;
      // Prefer the voices loaded via the voiceschanged listener; fall back
      // to a fresh read in case they arrived after the last render.
      const availableVoices = voices.length > 0 ? voices : synth.getVoices();
      const voice = pickVoice(availableVoices, bcp47);
      if (voice) utterance.voice = voice;
      utterance.onend = () => setStatus('idle');
      utterance.onerror = (e) => {
        // 'canceled' / 'interrupted' fire on every intentional stop —
        // not an error, just go quiet.
        if (e.error === 'canceled' || e.error === 'interrupted') {
          setStatus('idle');
          return;
        }
        setStatus('idle');
        setError('Audio playback failed in this browser. Please try again.');
      };

      synth.speak(utterance);
      setStatus('playing');
    },
    [supported, cleanText, bcp47, voices]
  );

  const handlePlay = () => {
    if (status === 'paused') {
      window.speechSynthesis.resume();
      setStatus('playing');
      return;
    }
    speak(rate);
  };

  const handlePause = () => {
    window.speechSynthesis.pause();
    setStatus('paused');
  };

  const handleStop = () => {
    window.speechSynthesis.cancel();
    setStatus('idle');
  };

  const handleRateChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const nextRate = Number(e.target.value);
    setRate(nextRate);
    // Restart at the new speed if we are mid-read; otherwise it applies
    // to the next play.
    if (status === 'playing' || status === 'paused') {
      speak(nextRate);
    }
  };

  // No speech support, or nothing to read: hide the control entirely.
  if (!supported || !cleanText) return null;

  const dark = variant === 'dark';

  return (
    <div
      className={className}
      onClick={(e) => e.stopPropagation()}
      role="group"
      aria-label={`${label} — audio summary`}
    >
      <div className="flex flex-wrap items-center gap-2">
        {status === 'idle' ? (
          <button
            type="button"
            onClick={handlePlay}
            title={`${label} — reads this aloud in your browser`}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm border text-[11px] font-mono font-medium transition-colors cursor-pointer ${
              dark
                ? 'bg-white text-neutral-950 border-white hover:bg-neutral-200'
                : 'bg-white text-neutral-950 border-neutral-300 hover:border-neutral-950 hover:bg-neutral-50'
            }`}
          >
            <Play className="w-3 h-3 fill-current" />
            <span>{label}</span>
          </button>
        ) : (
          <>
            <button
              type="button"
              onClick={status === 'playing' ? handlePause : handlePlay}
              title={status === 'playing' ? 'Pause reading' : 'Resume reading'}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm border text-[11px] font-mono font-medium transition-colors cursor-pointer ${
                dark
                  ? 'bg-white text-neutral-950 border-white hover:bg-neutral-200'
                  : 'bg-neutral-950 text-white border-neutral-950 hover:bg-neutral-800'
              }`}
            >
              {status === 'playing' ? (
                <>
                  <Pause className="w-3 h-3 fill-current" />
                  <span>Pause</span>
                </>
              ) : (
                <>
                  <Play className="w-3 h-3 fill-current" />
                  <span>Resume</span>
                </>
              )}
            </button>
            <button
              type="button"
              onClick={handleStop}
              title="Stop reading"
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm border text-[11px] font-mono font-medium transition-colors cursor-pointer ${
                dark
                  ? 'bg-transparent text-neutral-300 border-neutral-600 hover:text-white hover:border-neutral-300'
                  : 'bg-white text-neutral-600 border-neutral-300 hover:text-neutral-950 hover:border-neutral-950'
              }`}
            >
              <Square className="w-3 h-3 fill-current" />
              <span>Stop</span>
            </button>
          </>
        )}

        <label
          className={`inline-flex items-center gap-1 text-[11px] font-mono ${
            dark ? 'text-neutral-400' : 'text-neutral-500'
          }`}
        >
          <Volume2 className="w-3.5 h-3.5" aria-hidden="true" />
          <span className="sr-only">Playback speed</span>
          <select
            value={rate}
            onChange={handleRateChange}
            aria-label="Playback speed"
            title="Playback speed"
            className={`px-1.5 py-1 rounded-sm border text-[11px] font-mono cursor-pointer focus:outline-none ${
              dark
                ? 'bg-transparent text-neutral-200 border-neutral-600 focus:border-white'
                : 'bg-white text-neutral-950 border-neutral-300 focus:border-neutral-950'
            }`}
          >
            {SPEEDS.map((s) => (
              <option key={s} value={s} className="text-neutral-950">
                {s}×
              </option>
            ))}
          </select>
        </label>

        {status !== 'idle' && (
          <span
            className={`inline-flex items-center gap-1.5 text-[10px] font-mono ${
              dark ? 'text-neutral-400' : 'text-neutral-500'
            }`}
          >
            <span
              className={`w-1.5 h-1.5 rounded-full animate-pulse ${
                dark ? 'bg-white' : 'bg-neutral-950'
              }`}
            />
            <span>{status === 'playing' ? 'Reading aloud…' : 'Paused'}</span>
          </span>
        )}
      </div>

      {error && (
        <p
          role="status"
          className={`mt-1.5 text-[11px] font-mono leading-relaxed ${
            dark ? 'text-rose-300' : 'text-rose-700'
          }`}
        >
          {error}
        </p>
      )}
    </div>
  );
};

export default AudioPlayer;
