import React, { useState } from 'react';

/**
 * Global summary-language setting.
 *
 * CONVENTION (Batch 1, shared by Batch 2/3): every feature that renders
 * localized text (quiz, exam questions, flashcards, doubt answers, audio,
 * mind-map, ...) reads the same setting from localStorage key
 * `vyora-summary-language` via getSummaryLanguage() and sends it to the
 * backend as the `summary_language` request parameter. English ('en') is
 * the default. This component is the single UI for changing the setting.
 */
export const SUMMARY_LANGUAGE_STORAGE_KEY = 'vyora-summary-language';

export interface SummaryLanguageOption {
  code: string;
  label: string;
}

export const SUMMARY_LANGUAGES: SummaryLanguageOption[] = [
  { code: 'en', label: 'English' },
  { code: 'hinglish', label: 'Hinglish' },
  { code: 'hi', label: 'Hindi' },
  { code: 'bn', label: 'Bengali' },
  { code: 'ta', label: 'Tamil' },
  { code: 'te', label: 'Telugu' },
  { code: 'mr', label: 'Marathi' },
  { code: 'kn', label: 'Kannada' },
  { code: 'ml', label: 'Malayalam' },
  { code: 'pa', label: 'Punjabi' },
  { code: 'gu', label: 'Gujarati' },
  { code: 'ur', label: 'Urdu' },
  { code: 'or', label: 'Odia' },
  { code: 'as', label: 'Assamese' },
];

/** Read the current global summary-language setting. Defaults to 'en'. */
export function getSummaryLanguage(): string {
  try {
    const stored = localStorage.getItem(SUMMARY_LANGUAGE_STORAGE_KEY);
    if (stored && SUMMARY_LANGUAGES.some((l) => l.code === stored)) return stored;
  } catch {
    // localStorage unavailable (e.g. private mode) — fall back to English
  }
  return 'en';
}

/** Persist the global summary-language setting. */
export function setSummaryLanguage(code: string): void {
  try {
    localStorage.setItem(SUMMARY_LANGUAGE_STORAGE_KEY, code);
  } catch {
    // localStorage unavailable — setting applies for this session only
  }
}

/** Display label for a language code (e.g. 'hinglish' -> 'Hinglish'). */
export function getSummaryLanguageLabel(code?: string): string {
  return SUMMARY_LANGUAGES.find((l) => l.code === code)?.label || 'English';
}

interface LanguagePickerProps {
  /** Controlled value. When omitted, the picker manages its own state seeded from localStorage. */
  value?: string;
  /** Fired after the global setting has been written to localStorage. */
  onChange?: (code: string) => void;
  className?: string;
  id?: string;
}

export const LanguagePicker: React.FC<LanguagePickerProps> = ({
  value,
  onChange,
  className,
  id,
}) => {
  const [internalValue, setInternalValue] = useState<string>(() => getSummaryLanguage());
  const current = value ?? internalValue;

  const handleChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const code = e.target.value;
    setSummaryLanguage(code);
    setInternalValue(code);
    onChange?.(code);
  };

  return (
    <select
      id={id}
      value={current}
      onChange={handleChange}
      aria-label="Summary language"
      title="Summary language"
      className={
        className ||
        'px-2 py-1.5 bg-white border border-neutral-300 rounded-sm text-xs font-mono text-neutral-950 focus:outline-none focus:border-neutral-950'
      }
    >
      {SUMMARY_LANGUAGES.map((lang) => (
        <option key={lang.code} value={lang.code}>
          {lang.label}
        </option>
      ))}
    </select>
  );
};

export default LanguagePicker;
