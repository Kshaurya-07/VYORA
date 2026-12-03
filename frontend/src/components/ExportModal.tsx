import React, { useEffect, useMemo, useState } from 'react';
import { MediaAnalysisResult, Quiz, Note, KeyTakeaway } from '../lib/types';
import { fetchQuiz, fetchNotes } from '../lib/api';
import {
  X,
  FileText,
  Download,
  Check,
  Copy,
  Code,
  Printer,
  FileDown,
  FileImage,
} from 'lucide-react';

interface ExportModalProps {
  isOpen: boolean;
  onClose: () => void;
  analysis: MediaAnalysisResult;
}

type SectionId =
  | 'summary'
  | 'takeaways'
  | 'chapters'
  | 'transcript'
  | 'quiz'
  | 'notes'
  | 'examNote';

type ExportFormat = 'markdown' | 'json' | 'pdf' | 'word' | 'png' | 'jpg';

/* ------------------------------------------------------------------ */
/* Content model: one canonical block list per section, rendered into */
/* Markdown / HTML (Word + print) / canvas lines / JSON from here.    */
/* ------------------------------------------------------------------ */

type Block =
  | { kind: 'h1'; text: string }
  | { kind: 'h2'; text: string }
  | { kind: 'h3'; text: string }
  | { kind: 'p'; text: string }
  | { kind: 'li'; text: string }
  | { kind: 'qa'; q: string; a: string };

interface ExportSectionData {
  id: SectionId;
  label: string;
  blocks: Block[];
  json: unknown;
}

const SECTION_DEFS: { id: SectionId; label: string }[] = [
  { id: 'summary', label: 'Summary' },
  { id: 'takeaways', label: 'Key Takeaways' },
  { id: 'chapters', label: 'Chapters' },
  { id: 'transcript', label: 'Transcript' },
  { id: 'quiz', label: 'Quiz' },
  { id: 'notes', label: 'Notes' },
  { id: 'examNote', label: 'Exam Note' },
];

const FORMAT_DEFS: { id: ExportFormat; label: string; ext: string }[] = [
  { id: 'markdown', label: 'Markdown', ext: '.md' },
  { id: 'json', label: 'JSON', ext: '.json' },
  { id: 'pdf', label: 'PDF', ext: '.pdf' },
  { id: 'word', label: 'Word', ext: '.doc' },
  { id: 'png', label: 'PNG', ext: '.png' },
  { id: 'jpg', label: 'JPG', ext: '.jpg' },
];

const takeawayText = (k: string | KeyTakeaway): string =>
  typeof k === 'string' ? k : k.text;

const formatSeconds = (seconds: number): string => {
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}:${s.toString().padStart(2, '0')}`;
};

const escapeHtml = (s: string): string =>
  s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

function buildSections(
  analysis: MediaAnalysisResult,
  quiz: Quiz | null,
  quizLoaded: boolean,
  notes: Note[]
): ExportSectionData[] {
  const summaryBlocks: Block[] = [
    { kind: 'h2', text: 'Summary' },
    {
      kind: 'p',
      text: `Duration: ${analysis.duration_formatted} | Media Type: ${analysis.media_type} | Processed: ${analysis.created_at}`,
    },
  ];
  if (analysis.tldr_one_line) {
    summaryBlocks.push({ kind: 'p', text: `TL;DR: ${analysis.tldr_one_line}` });
  }
  if (analysis.tldr_short) {
    summaryBlocks.push({ kind: 'p', text: analysis.tldr_short });
  }
  if (analysis.overview) {
    summaryBlocks.push({ kind: 'h3', text: 'Overview' });
    summaryBlocks.push({ kind: 'p', text: analysis.overview });
  }
  if (analysis.executive_summary) {
    summaryBlocks.push({ kind: 'h3', text: 'Executive Summary' });
    summaryBlocks.push({ kind: 'p', text: analysis.executive_summary });
  }
  if (analysis.simple_summary) {
    summaryBlocks.push({ kind: 'h3', text: 'Simple Summary' });
    summaryBlocks.push({ kind: 'p', text: analysis.simple_summary });
  }
  if (analysis.summary_localized) {
    summaryBlocks.push({
      kind: 'h3',
      text: `Summary (${analysis.summary_language || 'localized'})`,
    });
    summaryBlocks.push({ kind: 'p', text: analysis.summary_localized });
  }

  const takeawayBlocks: Block[] = [{ kind: 'h2', text: 'Key Takeaways' }];
  if (analysis.key_takeaways.length === 0) {
    takeawayBlocks.push({ kind: 'p', text: 'No key takeaways recorded.' });
  }
  analysis.key_takeaways.forEach((k) => {
    const text = takeawayText(k);
    const stamp =
      typeof k !== 'string' && k.timestamp_seconds != null
        ? ` [${formatSeconds(k.timestamp_seconds)}]`
        : '';
    takeawayBlocks.push({ kind: 'li', text: `${text}${stamp}` });
  });
  if (analysis.key_takeaways_localized && analysis.key_takeaways_localized.length > 0) {
    takeawayBlocks.push({
      kind: 'h3',
      text: `Key Takeaways (${analysis.summary_language || 'localized'})`,
    });
    analysis.key_takeaways_localized.forEach((t) =>
      takeawayBlocks.push({ kind: 'li', text: t })
    );
  }

  const chapterBlocks: Block[] = [{ kind: 'h2', text: 'Timestamped Chapters' }];
  if (analysis.chapters.length === 0) {
    chapterBlocks.push({ kind: 'p', text: 'No chapters available.' });
  }
  analysis.chapters.forEach((ch) => {
    chapterBlocks.push({
      kind: 'h3',
      text: `[${ch.start_time_formatted} - ${ch.end_time_formatted}] ${ch.title}`,
    });
    chapterBlocks.push({ kind: 'p', text: ch.summary });
    if (ch.key_moments && ch.key_moments.length > 0) {
      chapterBlocks.push({ kind: 'p', text: 'Key Moments:' });
      ch.key_moments.forEach((km) => chapterBlocks.push({ kind: 'li', text: km }));
    }
  });

  const transcriptBlocks: Block[] = [{ kind: 'h2', text: 'Full Transcript' }];
  if (analysis.transcript.length === 0) {
    transcriptBlocks.push({ kind: 'p', text: 'No transcript available.' });
  }
  analysis.transcript.forEach((t) => {
    transcriptBlocks.push({
      kind: 'p',
      text: `[${t.start_time_formatted}] ${t.speaker || 'Speaker'}: ${t.text}`,
    });
  });

  const quizBlocks: Block[] = [{ kind: 'h2', text: 'Quiz' }];
  if (!quizLoaded) {
    quizBlocks.push({ kind: 'p', text: 'Quiz data is still loading…' });
  } else if (!quiz || quiz.questions.length === 0) {
    quizBlocks.push({
      kind: 'p',
      text: 'No quiz generated yet for this lecture. Generate a quiz from the Quiz tab first.',
    });
  } else {
    quiz.questions.forEach((q, i) => {
      quizBlocks.push({ kind: 'h3', text: `Q${i + 1}. ${q.question}` });
      q.options.forEach((opt, oi) => {
        const letter = String.fromCharCode(65 + oi);
        const correct = oi === q.correct_answer_index ? ' ✓ (correct answer)' : '';
        quizBlocks.push({ kind: 'li', text: `${letter}. ${opt}${correct}` });
      });
      if (q.explanation) {
        quizBlocks.push({ kind: 'p', text: `Explanation: ${q.explanation}` });
      }
      if (q.timestamp) {
        quizBlocks.push({ kind: 'p', text: `Timestamp: [${q.timestamp.formatted}]` });
      }
    });
  }

  const noteBlocks: Block[] = [{ kind: 'h2', text: 'Notes' }];
  if (notes.length === 0) {
    noteBlocks.push({
      kind: 'p',
      text: 'No personal notes saved for this lecture yet.',
    });
  }
  notes.forEach((n) => {
    const stamp = n.timestamp_formatted ? ` [${n.timestamp_formatted}]` : '';
    noteBlocks.push({ kind: 'h3', text: `${n.title}${stamp}` });
    noteBlocks.push({ kind: 'p', text: n.content });
  });

  const examBlocks: Block[] = [{ kind: 'h2', text: 'Exam Note' }];
  const exam = analysis.exam_note;
  if (!exam) {
    examBlocks.push({
      kind: 'p',
      text: 'No exam note generated yet for this lecture. Generate one from the Exam Note section first.',
    });
  } else {
    if (exam.definitions.length > 0) {
      examBlocks.push({ kind: 'h3', text: 'Definitions' });
      exam.definitions.forEach((d) =>
        examBlocks.push({ kind: 'li', text: `${d.term} — ${d.definition}` })
      );
    }
    if (exam.concepts.length > 0) {
      examBlocks.push({ kind: 'h3', text: 'Key Concepts' });
      exam.concepts.forEach((c) =>
        examBlocks.push({ kind: 'li', text: `${c.title}: ${c.explanation}` })
      );
    }
    if (exam.formulas.length > 0) {
      examBlocks.push({ kind: 'h3', text: 'Formulas' });
      exam.formulas.forEach((f) => examBlocks.push({ kind: 'li', text: f }));
    }
    if (exam.must_remember.length > 0) {
      examBlocks.push({ kind: 'h3', text: 'Must Remember' });
      exam.must_remember.forEach((m) => examBlocks.push({ kind: 'li', text: m }));
    }
    if (exam.likely_questions.length > 0) {
      examBlocks.push({ kind: 'h3', text: 'Likely Questions' });
      exam.likely_questions.forEach((lq) =>
        examBlocks.push({ kind: 'qa', q: lq.question, a: lq.answer })
      );
    }
  }

  return [
    {
      id: 'summary',
      label: 'Summary',
      blocks: summaryBlocks,
      json: {
        tldr_one_line: analysis.tldr_one_line,
        tldr_short: analysis.tldr_short,
        overview: analysis.overview,
        executive_summary: analysis.executive_summary,
        simple_summary: analysis.simple_summary,
        summary_localized: analysis.summary_localized,
        summary_language: analysis.summary_language,
      },
    },
    {
      id: 'takeaways',
      label: 'Key Takeaways',
      blocks: takeawayBlocks,
      json: {
        items: analysis.key_takeaways.map((k) =>
          typeof k === 'string'
            ? { text: k }
            : { text: k.text, timestamp_seconds: k.timestamp_seconds, priority: k.priority }
        ),
        localized: analysis.key_takeaways_localized,
      },
    },
    { id: 'chapters', label: 'Chapters', blocks: chapterBlocks, json: analysis.chapters },
    { id: 'transcript', label: 'Transcript', blocks: transcriptBlocks, json: analysis.transcript },
    {
      id: 'quiz',
      label: 'Quiz',
      blocks: quizBlocks,
      json: quiz ?? { generated: false, note: 'No quiz generated yet' },
    },
    { id: 'notes', label: 'Notes', blocks: noteBlocks, json: notes },
    {
      id: 'examNote',
      label: 'Exam Note',
      blocks: examBlocks,
      json: exam ?? null,
    },
  ];
}

/* ------------------------------------------------------------------ */
/* Renderers                                                           */
/* ------------------------------------------------------------------ */

function blocksToMarkdown(title: string, sections: ExportSectionData[]): string {
  let md = `# ${title}\n\n`;
  sections.forEach((section) => {
    section.blocks.forEach((b) => {
      if (b.kind === 'h2') md += `## ${b.text}\n\n`;
      else if (b.kind === 'h3') md += `### ${b.text}\n\n`;
      else if (b.kind === 'p') md += `${b.text}\n\n`;
      else if (b.kind === 'li') md += `- ${b.text}\n`;
      else if (b.kind === 'qa') md += `**Q:** ${b.q}\n\n**A:** ${b.a}\n\n`;
    });
    md += `\n`;
  });
  return md;
}

function blocksToHtml(title: string, sections: ExportSectionData[]): string {
  let html = `<h1>${escapeHtml(title)}</h1>`;
  sections.forEach((section) => {
    let inList = false;
    const closeList = () => {
      if (inList) {
        html += '</ul>';
        inList = false;
      }
    };
    section.blocks.forEach((b) => {
      if (b.kind === 'h2') {
        closeList();
        html += `<h2>${escapeHtml(b.text)}</h2>`;
      } else if (b.kind === 'h3') {
        closeList();
        html += `<h3>${escapeHtml(b.text)}</h3>`;
      } else if (b.kind === 'p') {
        closeList();
        html += `<p>${escapeHtml(b.text)}</p>`;
      } else if (b.kind === 'li') {
        if (!inList) {
          html += '<ul>';
          inList = true;
        }
        html += `<li>${escapeHtml(b.text)}</li>`;
      } else if (b.kind === 'qa') {
        closeList();
        html += `<p><strong>Q:</strong> ${escapeHtml(b.q)}</p><p><strong>A:</strong> ${escapeHtml(b.a)}</p>`;
      }
    });
    closeList();
  });
  return html;
}

const downloadBlob = (blob: Blob, filename: string): void => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.setAttribute('download', filename);
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
};

/* Canvas image export: draws the selected sections' text with wrapping. */
function exportImage(
  title: string,
  sections: ExportSectionData[],
  mime: 'image/png' | 'image/jpeg',
  filename: string
): void {
  const WIDTH = 1000;
  const PAD = 56;
  const MAX_TEXT_WIDTH = WIDTH - PAD * 2;
  const MAX_HEIGHT = 16384;

  interface DrawLine {
    text: string;
    font: string;
    lineHeight: number;
    indent: number;
    gapBefore: number;
  }

  const canvas = document.createElement('canvas');
  canvas.width = WIDTH;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  const wrap = (text: string, font: string, maxWidth: number): string[] => {
    ctx.font = font;
    const words = text.split(/\s+/).filter(Boolean);
    const lines: string[] = [];
    let current = '';
    words.forEach((word) => {
      const trial = current ? `${current} ${word}` : word;
      if (ctx.measureText(trial).width > maxWidth && current) {
        lines.push(current);
        current = word;
      } else {
        current = trial;
      }
    });
    if (current) lines.push(current);
    return lines.length > 0 ? lines : [''];
  };

  const pushBlock = (out: DrawLine[], b: Block) => {
    if (b.kind === 'h1') {
      wrap(b.text, '700 28px sans-serif', MAX_TEXT_WIDTH).forEach((t) =>
        out.push({ text: t, font: '700 28px sans-serif', lineHeight: 38, indent: 0, gapBefore: 10 })
      );
    } else if (b.kind === 'h2') {
      wrap(b.text, '700 20px sans-serif', MAX_TEXT_WIDTH).forEach((t) =>
        out.push({ text: t, font: '700 20px sans-serif', lineHeight: 30, indent: 0, gapBefore: 22 })
      );
    } else if (b.kind === 'h3') {
      wrap(b.text, '700 16px sans-serif', MAX_TEXT_WIDTH).forEach((t) =>
        out.push({ text: t, font: '700 16px sans-serif', lineHeight: 24, indent: 0, gapBefore: 14 })
      );
    } else if (b.kind === 'p') {
      wrap(b.text, '400 15px sans-serif', MAX_TEXT_WIDTH).forEach((t) =>
        out.push({ text: t, font: '400 15px sans-serif', lineHeight: 24, indent: 0, gapBefore: 4 })
      );
    } else if (b.kind === 'li') {
      wrap(`•  ${b.text}`, '400 15px sans-serif', MAX_TEXT_WIDTH - 20).forEach((t) =>
        out.push({ text: t, font: '400 15px sans-serif', lineHeight: 24, indent: 20, gapBefore: 2 })
      );
    } else if (b.kind === 'qa') {
      wrap(`Q: ${b.q}`, '700 15px sans-serif', MAX_TEXT_WIDTH).forEach((t) =>
        out.push({ text: t, font: '700 15px sans-serif', lineHeight: 24, indent: 0, gapBefore: 8 })
      );
      wrap(`A: ${b.a}`, '400 15px sans-serif', MAX_TEXT_WIDTH).forEach((t) =>
        out.push({ text: t, font: '400 15px sans-serif', lineHeight: 24, indent: 0, gapBefore: 2 })
      );
    }
  };

  const lines: DrawLine[] = [];
  pushBlock(lines, { kind: 'h1', text: title });
  sections.forEach((section) => section.blocks.forEach((b) => pushBlock(lines, b)));

  // Height cap: browsers refuse canvases taller than ~16384px. Truncate
  // gracefully instead of failing silently on very long transcripts.
  let totalHeight = PAD * 2;
  let fitted = lines;
  let truncated = false;
  for (let i = 0; i < lines.length; i++) {
    const h = lines[i].gapBefore + lines[i].lineHeight;
    if (totalHeight + h > MAX_HEIGHT - PAD) {
      fitted = lines.slice(0, i);
      truncated = true;
      break;
    }
    totalHeight += h;
  }
  if (truncated) {
    totalHeight += 30;
    fitted = [
      ...fitted,
      {
        text: '(Content truncated — export as PDF or Markdown for the full version.)',
        font: 'italic 400 14px sans-serif',
        lineHeight: 24,
        indent: 0,
        gapBefore: 16,
      },
    ];
  }

  canvas.height = Math.max(totalHeight, 200);
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = '#000000';
  ctx.textBaseline = 'top';

  let y = PAD;
  fitted.forEach((line) => {
    y += line.gapBefore;
    ctx.font = line.font;
    ctx.fillText(line.text, PAD + line.indent, y);
    y += line.lineHeight;
  });

  canvas.toBlob(
    (blob) => {
      if (blob) downloadBlob(blob, filename);
    },
    mime,
    0.92
  );
}

/* ------------------------------------------------------------------ */
/* Component                                                           */
/* ------------------------------------------------------------------ */

export const ExportModal: React.FC<ExportModalProps> = ({ isOpen, onClose, analysis }) => {
  const [copied, setCopied] = useState(false);
  const [exportFormat, setExportFormat] = useState<ExportFormat>('markdown');
  const [selected, setSelected] = useState<Record<SectionId, boolean>>({
    summary: true,
    takeaways: true,
    chapters: true,
    transcript: true,
    quiz: true,
    notes: true,
    examNote: true,
  });
  const [quiz, setQuiz] = useState<Quiz | null>(null);
  const [quizLoaded, setQuizLoaded] = useState(false);
  const [notes, setNotes] = useState<Note[]>([]);
  const [extrasLoading, setExtrasLoading] = useState(false);

  // Quiz + user notes live outside App state, so fetch them when the modal opens.
  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    setExtrasLoading(true);
    setQuizLoaded(false);
    Promise.all([
      fetchQuiz(analysis.file_id)
        .then((q) => q)
        .catch(() => null),
      fetchNotes(analysis.file_id).catch(() => [] as Note[]),
    ]).then(([q, n]) => {
      if (cancelled) return;
      setQuiz(q);
      setQuizLoaded(true);
      setNotes(n);
      setExtrasLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [isOpen, analysis.file_id]);

  const allSections = useMemo(
    () => buildSections(analysis, quiz, quizLoaded, notes),
    [analysis, quiz, quizLoaded, notes]
  );

  const selectedSections = useMemo(
    () => allSections.filter((s) => selected[s.id]),
    [allSections, selected]
  );

  const selectedCount = selectedSections.length;
  const allSelected = selectedCount === SECTION_DEFS.length;

  const markdownPreview = useMemo(
    () => blocksToMarkdown(analysis.title, selectedSections),
    [analysis.title, selectedSections]
  );

  const formatDef =
    FORMAT_DEFS.find((f) => f.id === exportFormat) || FORMAT_DEFS[0];

  const summaryLine =
    selectedCount === 0
      ? 'Nothing selected — pick at least one section'
      : `${selectedSections.map((s) => s.label).join(' + ')} → ${formatDef.label} (${formatDef.ext})`;

  const sectionCountLabel = (id: SectionId): string => {
    switch (id) {
      case 'summary':
        return 'overview + TL;DR';
      case 'takeaways':
        return `${analysis.key_takeaways.length} item${analysis.key_takeaways.length === 1 ? '' : 's'}`;
      case 'chapters':
        return `${analysis.chapters.length} chapter${analysis.chapters.length === 1 ? '' : 's'}`;
      case 'transcript':
        return `${analysis.transcript.length} segment${analysis.transcript.length === 1 ? '' : 's'}`;
      case 'quiz':
        if (!quizLoaded) return 'loading…';
        return quiz ? `${quiz.questions.length} questions` : 'not generated yet';
      case 'notes':
        return `${notes.length} note${notes.length === 1 ? '' : 's'}`;
      case 'examNote':
        return analysis.exam_note ? 'ready' : 'not generated yet';
      default:
        return '';
    }
  };

  const toggleSection = (id: SectionId) => {
    setSelected((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const toggleAll = () => {
    const next = !allSelected;
    const nextSelected = {} as Record<SectionId, boolean>;
    SECTION_DEFS.forEach((s) => {
      nextSelected[s.id] = next;
    });
    setSelected(nextSelected);
  };

  if (!isOpen) return null;

  const baseFilename = analysis.file_id || 'vyora-knowledge';

  const handleCopy = () => {
    navigator.clipboard.writeText(markdownPreview);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleExport = () => {
    if (selectedCount === 0) return;

    if (exportFormat === 'markdown') {
      downloadBlob(
        new Blob([markdownPreview], { type: 'text/markdown;charset=utf-8;' }),
        `${baseFilename}.md`
      );
    } else if (exportFormat === 'json') {
      const sectionsJson: Record<string, unknown> = {};
      selectedSections.forEach((s) => {
        sectionsJson[s.id] = s.json;
      });
      const payload = {
        title: analysis.title,
        file_id: analysis.file_id,
        exported_at: new Date().toISOString(),
        sections: sectionsJson,
      };
      downloadBlob(
        new Blob([JSON.stringify(payload, null, 2)], {
          type: 'application/json;charset=utf-8;',
        }),
        `${baseFilename}.json`
      );
    } else if (exportFormat === 'pdf') {
      // Print stylesheet (index.css) hides the app and shows only the
      // hidden print view; the user picks "Save as PDF" in the dialog.
      window.print();
    } else if (exportFormat === 'word') {
      const bodyHtml = blocksToHtml(analysis.title, selectedSections);
      const docHtml =
        `<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word" xmlns="http://www.w3.org/TR/REC-html40">` +
        `<head><meta charset="utf-8"><title>${escapeHtml(analysis.title)}</title>` +
        `<style>body{font-family:Georgia,serif;color:#000;}h1{font-size:22pt;}h2{font-size:15pt;border-bottom:1pt solid #999;padding-bottom:4pt;}h3{font-size:12pt;}p,li{font-size:11pt;line-height:1.6;}</style></head>` +
        `<body>${bodyHtml}</body></html>`;
      downloadBlob(
        new Blob([docHtml], { type: 'application/msword;charset=utf-8;' }),
        `${baseFilename}.doc`
      );
    } else if (exportFormat === 'png') {
      exportImage(analysis.title, selectedSections, 'image/png', `${baseFilename}.png`);
    } else if (exportFormat === 'jpg') {
      exportImage(analysis.title, selectedSections, 'image/jpeg', `${baseFilename}.jpg`);
    }
  };

  const exportButtonLabel =
    exportFormat === 'pdf'
      ? 'Print / Save as PDF'
      : `Download ${formatDef.ext}`;

  const formatIcon = (id: ExportFormat) => {
    switch (id) {
      case 'markdown':
        return <FileText className="w-3.5 h-3.5" />;
      case 'json':
        return <Code className="w-3.5 h-3.5" />;
      case 'pdf':
        return <Printer className="w-3.5 h-3.5" />;
      case 'word':
        return <FileDown className="w-3.5 h-3.5" />;
      case 'png':
      case 'jpg':
        return <FileImage className="w-3.5 h-3.5" />;
      default:
        return <FileText className="w-3.5 h-3.5" />;
    }
  };

  // Print view: hidden on screen, shown alone by the @media print rules
  // in index.css. Rendered from the same selected sections as the export.
  const printHtml = blocksToHtml(analysis.title, selectedSections);

  return (
    <>
      <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-neutral-950/40 backdrop-blur-sm animate-fade-in text-left">
        <div className="relative w-full max-w-2xl bg-white border border-neutral-300 rounded-sm p-6 shadow-xl flex flex-col max-h-[85vh] space-y-4">
          {/* Header */}
          <div className="flex items-center justify-between pb-3 border-b border-neutral-200">
            <div className="flex items-center gap-2.5">
              <div className="w-7 h-7 rounded-sm bg-neutral-100 border border-neutral-200 flex items-center justify-center text-neutral-950">
                <FileText className="w-4 h-4" />
              </div>
              <div>
                <div className="text-[10px] font-mono text-neutral-500 tracking-wider uppercase">
                  [ EXPORT / ARTIFACT COMPILER ]
                </div>
                <h3 className="font-bold text-neutral-950 text-sm">Export structured intelligence</h3>
              </div>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="p-1 rounded-sm text-neutral-400 hover:text-neutral-950 hover:bg-neutral-100 transition-colors"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          {/* 1 — What to export */}
          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="text-[10px] font-mono text-neutral-500 tracking-wider uppercase">
                1 · What to export
              </span>
              <button
                type="button"
                onClick={toggleAll}
                className="text-[11px] font-mono text-neutral-950 underline underline-offset-2 hover:text-neutral-600"
              >
                {allSelected ? 'Deselect all' : 'Select all'}
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              {SECTION_DEFS.map((def) => (
                <label
                  key={def.id}
                  className={`flex items-center gap-2.5 px-3 py-2 rounded-sm border cursor-pointer transition-colors ${
                    selected[def.id]
                      ? 'bg-neutral-950 text-white border-neutral-950'
                      : 'bg-white text-neutral-800 border-neutral-300 hover:border-neutral-950'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={selected[def.id]}
                    onChange={() => toggleSection(def.id)}
                    className="accent-neutral-950 w-3.5 h-3.5 shrink-0"
                  />
                  <span className="text-xs font-medium leading-none">{def.label}</span>
                  <span
                    className={`ml-auto text-[10px] font-mono leading-none ${
                      selected[def.id] ? 'text-neutral-400' : 'text-neutral-400'
                    }`}
                  >
                    {sectionCountLabel(def.id)}
                  </span>
                </label>
              ))}
              <div className="flex items-center px-3 py-2 text-[11px] font-mono text-neutral-500">
                {extrasLoading
                  ? 'Loading quiz & notes…'
                  : `${analysis.chapters.length} chapters · ${analysis.transcript.length} dialogue segments`}
              </div>
            </div>
          </div>

          {/* 2 — Format */}
          <div>
            <span className="block text-[10px] font-mono text-neutral-500 tracking-wider uppercase mb-2">
              2 · Format
            </span>
            <div className="grid grid-cols-3 gap-2">
              {FORMAT_DEFS.map((f) => (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => setExportFormat(f.id)}
                  className={`flex items-center justify-center gap-1.5 px-2 py-2 rounded-sm border font-mono text-xs transition-all ${
                    exportFormat === f.id
                      ? 'bg-neutral-950 text-white border-neutral-950 font-medium shadow-sm'
                      : 'bg-white text-neutral-600 border-neutral-300 hover:text-neutral-950 hover:border-neutral-950'
                  }`}
                >
                  {formatIcon(f.id)}
                  <span>
                    {f.label.toUpperCase()} ({f.ext})
                  </span>
                </button>
              ))}
            </div>
          </div>

          {/* Live summary of what will be exported */}
          <div className="rounded-sm border border-neutral-300 bg-neutral-50 px-3 py-2 text-xs font-mono text-neutral-800 leading-relaxed">
            {summaryLine}
            {exportFormat === 'pdf' && selectedCount > 0 && (
              <span className="block text-neutral-500">
                Opens the print dialog — choose “Save as PDF” as the destination.
              </span>
            )}
            {exportFormat === 'word' && selectedCount > 0 && (
              <span className="block text-neutral-500">
                Downloads a .doc file Word opens natively.
              </span>
            )}
            {(exportFormat === 'png' || exportFormat === 'jpg') && selectedCount > 0 && (
              <span className="block text-neutral-500">
                Renders the text as a single tall image; very long transcripts are truncated — use PDF or Markdown for the full text.
              </span>
            )}
          </div>

          {/* Preview Area */}
          <div className="flex-1 overflow-hidden rounded-sm border border-neutral-300 bg-neutral-50 p-3 min-h-[140px]">
            <textarea
              readOnly
              value={
                selectedCount === 0
                  ? 'Select at least one section above to preview the export.'
                  : markdownPreview
              }
              className="w-full h-full bg-transparent text-xs font-mono text-neutral-900 resize-none focus:outline-none leading-relaxed"
            />
          </div>

          {/* Modal Actions */}
          <div className="flex items-center justify-between pt-3 border-t border-neutral-200">
            <button
              type="button"
              onClick={handleCopy}
              disabled={selectedCount === 0}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-sm bg-white hover:bg-neutral-100 border border-neutral-300 text-xs font-mono text-neutral-800 transition-colors disabled:opacity-40"
            >
              {copied ? (
                <>
                  <Check className="w-3.5 h-3.5 text-emerald-600" />
                  <span className="text-emerald-700">Copied to clipboard</span>
                </>
              ) : (
                <>
                  <Copy className="w-3.5 h-3.5 text-neutral-500" />
                  <span>Copy content</span>
                </>
              )}
            </button>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="px-3.5 py-1.5 rounded-sm text-xs font-mono text-neutral-600 hover:text-neutral-950 transition-colors"
              >
                Dismiss
              </button>
              <button
                type="button"
                onClick={handleExport}
                disabled={selectedCount === 0}
                className="flex items-center gap-2 px-4 py-1.5 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-xs font-medium font-mono transition-all disabled:opacity-40"
              >
                <Download className="w-3.5 h-3.5" />
                <span>{exportButtonLabel}</span>
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* Print-only view: hidden on screen, shown alone when printing. */}
      <div
        className="vyora-print-view"
        dangerouslySetInnerHTML={{ __html: printHtml }}
      />
    </>
  );
};
export default ExportModal;
