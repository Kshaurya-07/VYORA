import React, { useState, useEffect, useRef, useMemo } from 'react';
import { MediaAnalysisResult, KeyTakeaway, ExamNote, ExamQuestion, Note, Bookmark, Quiz, Flashcard, MindMap, ConceptGraph, PreparationStatus, PreparedFeature } from '../../lib/types';
import { VideoPlayer, VideoPlayerHandle, formatTimestamp, parseTimestamp } from '../VideoPlayer';
import { QuizPanel } from '../QuizPanel';
import { FlashcardsPanel } from '../Flashcards';
import { DoubtButton } from '../DoubtButton';
import { AudioPlayer } from '../AudioPlayer';
import { ExamMode } from '../ExamMode';
import { MindMapDiagram } from '../MindMap';
import { ConceptGraphDiagram } from '../ConceptGraph';
import { ChapterDetailModal, TakeawayContextModal, TakeawayChapterRef } from '../ChapterDetailModal';
import { SpatialTimeline3D } from '../3d/SpatialTimeline3D';
import { KnowledgeMap3D, KnowledgeGraphNode, KnowledgeGraphLink } from '../3d/KnowledgeMap3D';
import {
  fetchNotes,
  createNote,
  fetchBookmarks,
  createBookmark,
  askMediaQuestion,
  getMediaStreamUrl,
  fetchKnowledgeGraph,
  fetchQuiz,
  localizeProject,
  generateExamNote,
  generateExamQuestions,
  generateMindMap,
  generateConceptGraph,
  fetchFlashcards,
  createFlashcard,
  deleteFlashcard,
  prepareProject,
  fetchProjectDetails,
} from '../../lib/api';
import { LanguagePicker, getSummaryLanguage, getSummaryLanguageLabel } from '../LanguagePicker';
import {
  Play,
  Search,
  Bookmark as BookmarkIcon,
  Plus,
  ArrowLeft,
  X,
  Maximize2,
} from 'lucide-react';

interface WorkspacePageProps {
  analysis: MediaAnalysisResult;
  onBack: () => void;
  onOpenSettings: () => void;
  hasApiKey: boolean;
  /** From cross-video search: jump the player here once the workspace opens. */
  initialSeekSeconds?: number | null;
  /** Called after the initial seek is applied, so it does not repeat. */
  onInitialSeekConsumed?: () => void;
}

export const WorkspacePage: React.FC<WorkspacePageProps> = ({
  analysis,
  onBack,
  onOpenSettings,
  hasApiKey,
  initialSeekSeconds,
  onInitialSeekConsumed,
}) => {
  const [currentTime, setCurrentTime] = useState(0);
  const playerRef = useRef<VideoPlayerHandle>(null);

  // Active underlined text tab: Chapters | Transcript | Q&A | Quiz | Flashcards | Exam Mode | Map | Notes | Mind-map
  const [activeTab, setActiveTab] = useState<'chapters' | 'transcript' | 'qa' | 'quiz' | 'flashcards' | 'exam' | 'map' | 'notes' | 'mindmap'>('chapters');
  const [transcriptSearch, setTranscriptSearch] = useState('');

  // Localized summary (global language setting, shared via localStorage)
  const [summaryLanguage, setSummaryLanguage] = useState<string>(() => getSummaryLanguage());
  const [localizedSummary, setLocalizedSummary] = useState<string | undefined>(analysis.summary_localized);
  const [localizedTakeaways, setLocalizedTakeaways] = useState<string[] | undefined>(
    analysis.key_takeaways_localized
  );
  const [localizedLanguage, setLocalizedLanguage] = useState<string | undefined>(analysis.summary_language);
  const [isLocalizing, setIsLocalizing] = useState(false);

  // Revision checklist state, persisted per file in localStorage
  const [revisedIndices, setRevisedIndices] = useState<Set<number>>(new Set());
  useEffect(() => {
    try {
      const raw = localStorage.getItem(`vyora-revision-${analysis.file_id}`);
      setRevisedIndices(raw ? new Set(JSON.parse(raw) as number[]) : new Set());
    } catch {
      setRevisedIndices(new Set());
    }
  }, [analysis.file_id]);

  const toggleRevised = (idx: number) => {
    setRevisedIndices((prev) => {
      const next = new Set(prev);
      if (next.has(idx)) next.delete(idx);
      else next.add(idx);
      try {
        localStorage.setItem(`vyora-revision-${analysis.file_id}`, JSON.stringify([...next]));
      } catch {
        // storage unavailable — checklist still works for this session
      }
      return next;
    });
  };

  // Exam-friendly auto-generated note (Notes tab, top of the panel)
  const [examNote, setExamNote] = useState<ExamNote | undefined>(analysis.exam_note);
  const [examNoteLanguage, setExamNoteLanguage] = useState<string | undefined>(
    analysis.exam_note_language
  );
  const [isGeneratingExamNote, setIsGeneratingExamNote] = useState(false);
  const [examNoteError, setExamNoteError] = useState<string | null>(null);

  const handleGenerateExamNote = async (language: string) => {
    setIsGeneratingExamNote(true);
    setExamNoteError(null);
    try {
      const res = await generateExamNote(analysis.file_id, language);
      setExamNote(res.exam_note);
      setExamNoteLanguage(res.exam_note_language || language);
    } catch (err: any) {
      setExamNoteError(err.message || 'Failed to generate exam note.');
    } finally {
      setIsGeneratingExamNote(false);
    }
  };

  // Exam Mode — likely exam questions (Exam Mode tab). Generated once per
  // language and stored on the project; answers stay hidden until tapped.
  const [examQuestions, setExamQuestions] = useState<ExamQuestion[] | undefined>(
    analysis.exam_questions
  );
  const [examQuestionsLanguage, setExamQuestionsLanguage] = useState<string | undefined>(
    analysis.exam_questions_language
  );
  const [isGeneratingExamQuestions, setIsGeneratingExamQuestions] = useState(false);
  const [examQuestionsError, setExamQuestionsError] = useState<string | null>(null);

  const handleGenerateExamQuestions = async (language: string) => {
    setIsGeneratingExamQuestions(true);
    setExamQuestionsError(null);
    try {
      const res = await generateExamQuestions(analysis.file_id, language);
      setExamQuestions(res.exam_questions);
      setExamQuestionsLanguage(res.exam_questions_language || language);
    } catch (err: any) {
      setExamQuestionsError(err.message || 'Failed to generate exam questions.');
    } finally {
      setIsGeneratingExamQuestions(false);
    }
  };

  // Seek to where an exam question's topic is discussed: its own timestamp
  // when known, else the start of the chapter it comes from.
  const handleExamQuestionSeek = (q: ExamQuestion) => {
    if (q.timestamp_seconds != null) {
      handleSeek(q.timestamp_seconds);
      return;
    }
    const chapter = analysis.chapters.find((c) => c.title === q.chapter);
    if (chapter) handleSeek(chapter.start_time);
  };

  // Mind-map (Batch 3 feature 3) — branching tree of the whole lecture.
  // Generated once per language and stored on the project.
  const [mindmap, setMindmap] = useState<MindMap | undefined>(analysis.mindmap);
  const [mindmapLanguage, setMindmapLanguage] = useState<string | undefined>(
    analysis.mindmap_language
  );
  const [isGeneratingMindMap, setIsGeneratingMindMap] = useState(false);
  const [mindmapError, setMindmapError] = useState<string | null>(null);

  const handleGenerateMindMap = async (language: string) => {
    setIsGeneratingMindMap(true);
    setMindmapError(null);
    try {
      const res = await generateMindMap(analysis.file_id, language);
      setMindmap(res.mindmap);
      setMindmapLanguage(res.mindmap_language || language);
    } catch (err: any) {
      setMindmapError(err.message || 'Failed to generate mind-map.');
    } finally {
      setIsGeneratingMindMap(false);
    }
  };

  // Interactive concept graph (step 4, EDT-013) — concepts + typed
  // relations, shown alongside the mind-map in the same tab. Generated
  // once per language, auto-prepared in the background, stored.
  const [mapView, setMapView] = useState<'mindmap' | 'concept'>('mindmap');
  const [conceptGraph, setConceptGraph] = useState<ConceptGraph | undefined>(
    analysis.concept_graph
  );
  const [conceptGraphLanguage, setConceptGraphLanguage] = useState<string | undefined>(
    analysis.concept_graph_language
  );
  const [isGeneratingConceptGraph, setIsGeneratingConceptGraph] = useState(false);
  const [conceptGraphError, setConceptGraphError] = useState<string | null>(null);

  const handleGenerateConceptGraph = async (language: string, force: boolean = false) => {
    setIsGeneratingConceptGraph(true);
    setConceptGraphError(null);
    try {
      const res = await generateConceptGraph(analysis.file_id, language, force);
      setConceptGraph(res.concept_graph);
      setConceptGraphLanguage(res.concept_graph_language || language);
    } catch (err: any) {
      setConceptGraphError(err.message || 'Failed to generate concept graph.');
    } finally {
      setIsGeneratingConceptGraph(false);
    }
  };

  const handleSummaryLanguageChange = async (code: string) => {
    setSummaryLanguage(code);
    // English is the base text — nothing to fetch for the summary.
    if (code !== 'en') {
      // This analysis already carries a localized summary in this language.
      if (analysis.summary_language === code && analysis.summary_localized) {
        setLocalizedSummary(analysis.summary_localized);
        setLocalizedTakeaways(analysis.key_takeaways_localized);
        setLocalizedLanguage(code);
      } else {
        setIsLocalizing(true);
        try {
          const res = await localizeProject(analysis.file_id, code);
          if (res.summary_localized || (res.key_takeaways_localized && res.key_takeaways_localized.length > 0)) {
            setLocalizedSummary(res.summary_localized);
            setLocalizedTakeaways(res.key_takeaways_localized);
            setLocalizedLanguage(res.summary_language || code);
          } else {
            // Empty translation — fall back to English.
            setLocalizedSummary(undefined);
            setLocalizedTakeaways(undefined);
            setLocalizedLanguage(code);
          }
        } catch (err) {
          console.error('Failed to localize summary:', err);
          // On failure, fall back to English.
          setLocalizedSummary(undefined);
          setLocalizedTakeaways(undefined);
          setLocalizedLanguage(code);
        } finally {
          setIsLocalizing(false);
        }
      }
    }
    // Keep the exam note in the global language too.
    if (examNote && examNoteLanguage && examNoteLanguage !== code) {
      void handleGenerateExamNote(code);
    }
    // Keep the exam questions in the global language too.
    if (examQuestions && examQuestionsLanguage && examQuestionsLanguage !== code) {
      void handleGenerateExamQuestions(code);
    }
    // Keep the mind-map in the global language too.
    if (mindmap && mindmapLanguage && mindmapLanguage !== code) {
      void handleGenerateMindMap(code);
    }
    // Keep the concept graph in the global language too.
    if (conceptGraph && conceptGraphLanguage && conceptGraphLanguage !== code) {
      void handleGenerateConceptGraph(code);
    }
  };

  // If the global language is not English and this analysis has no localized
  // text in that language yet, translate it on mount.
  useEffect(() => {
    if (summaryLanguage !== 'en' && localizedLanguage !== summaryLanguage) {
      handleSummaryLanguageChange(summaryLanguage);
    }
    // Mount-only: the picker drives later changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Flashcards (Batch 2 feature 3: KEYS -> FLASHCARD) — cards made from
  // key takeaways; newest first from the backend.
  const [flashcards, setFlashcards] = useState<Flashcard[]>([]);
  const [flashcardBusyIdx, setFlashcardBusyIdx] = useState<number | null>(null);
  const [flashcardDoneIdx, setFlashcardDoneIdx] = useState<number | null>(null);
  const flashcardDoneTimerRef = useRef<number | null>(null);

  const handleMakeFlashcard = async (takeaway: KeyTakeaway, idx: number) => {
    if (flashcardBusyIdx !== null) return;
    setFlashcardBusyIdx(idx);
    setFlashcardDoneIdx(null);
    try {
      const card = await createFlashcard(
        analysis.file_id,
        takeaway.text,
        takeaway.timestamp_seconds,
        summaryLanguage
      );
      setFlashcards((prev) => [card, ...prev]);
      setFlashcardDoneIdx(idx);
      if (flashcardDoneTimerRef.current !== null) {
        window.clearTimeout(flashcardDoneTimerRef.current);
      }
      flashcardDoneTimerRef.current = window.setTimeout(() => {
        setFlashcardDoneIdx(null);
      }, 4000);
    } catch (err) {
      console.error('Failed to create flashcard:', err);
    } finally {
      setFlashcardBusyIdx(null);
    }
  };

  // Auto-preparation (step 2): quiz, flashcards, exam note, exam
  // questions, mind-map and concept graph are pre-generated in the
  // background — after
  // processing, and backfilled here when an older project is opened.
  // No Generate click anywhere; tabs show "Preparing" only while the
  // content is genuinely still being made, then swap in ready content.
  const [preparation, setPreparation] = useState<PreparationStatus | undefined>(
    analysis.preparation
  );
  const [prepRetryNonce, setPrepRetryNonce] = useState(0);
  const prepRetryFailedRef = useRef(false);

  const featureState = (feature: PreparedFeature) =>
    preparation?.features?.[feature]?.status;
  const isPreparing = (feature: PreparedFeature) =>
    featureState(feature) === 'preparing';
  const preparationFailed = (feature: PreparedFeature) =>
    featureState(feature) === 'failed';
  const retryPreparation = () => {
    prepRetryFailedRef.current = true;
    setPrepRetryNonce((n) => n + 1);
  };

  useEffect(() => {
    if (analysis.file_id === 'demo_presentation') return;
    let cancelled = false;
    const sleep = (ms: number) =>
      new Promise((resolve) => window.setTimeout(resolve, ms));
    const refreshReadyContent = async () => {
      try {
        const [details, cards] = await Promise.all([
          fetchProjectDetails(analysis.file_id),
          fetchFlashcards(analysis.file_id).catch(() => null),
        ]);
        if (cancelled) return;
        if (details.exam_note) {
          setExamNote((prev) => prev ?? details.exam_note);
          setExamNoteLanguage((prev) => prev ?? details.exam_note_language);
        }
        if (details.exam_questions) {
          setExamQuestions((prev) => prev ?? details.exam_questions);
          setExamQuestionsLanguage(
            (prev) => prev ?? details.exam_questions_language
          );
        }
        if (details.mindmap) {
          setMindmap((prev) => prev ?? details.mindmap);
          setMindmapLanguage((prev) => prev ?? details.mindmap_language);
        }
        if (details.concept_graph) {
          setConceptGraph((prev) => prev ?? details.concept_graph);
          setConceptGraphLanguage(
            (prev) => prev ?? details.concept_graph_language
          );
        }
        if (cards) setFlashcards(cards);
      } catch {
        // Keep showing the preparing state; the loop retries.
      }
    };
    const run = async () => {
      for (let attempt = 0; attempt < 60 && !cancelled; attempt += 1) {
        try {
          const status = await prepareProject(
            analysis.file_id,
            prepRetryFailedRef.current
          );
          prepRetryFailedRef.current = false;
          if (cancelled) return;
          setPreparation(status);
          await refreshReadyContent();
          if (status.all_ready) return;
          const stillPreparing = Object.values(status.features).some(
            (f) => f.status === 'preparing'
          );
          if (!stillPreparing) return; // only failures left — retry is manual
        } catch {
          if (cancelled) return;
        }
        await sleep(3000);
      }
    };
    void run();
    return () => {
      cancelled = true;
    };
    // Runs on project open and on manual preparation retry.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysis.file_id, prepRetryNonce]);

  const handleDeleteFlashcard = async (cardId: string) => {
    try {
      await deleteFlashcard(analysis.file_id, cardId);
      setFlashcards((prev) => prev.filter((c) => c.id !== cardId));
    } catch (err) {
      console.error('Failed to delete flashcard:', err);
    }
  };

  // Notes and Bookmarks
  const [notes, setNotes] = useState<Note[]>([]);
  const [bookmarks, setBookmarks] = useState<Bookmark[]>([]);
  const [newNoteTitle, setNewNoteTitle] = useState('');
  const [newNoteContent, setNewNoteContent] = useState('');
  const [isAddingNote, setIsAddingNote] = useState(false);

  // 3D Knowledge Graph
  const [graphData, setGraphData] = useState<{ nodes: KnowledgeGraphNode[]; links: KnowledgeGraphLink[] }>({
    nodes: [],
    links: [],
  });

  // Chat state
  const [chatMessages, setChatMessages] = useState<
    { id: string; role: 'user' | 'assistant'; content: string; citations?: any[]; timestamp: string }[]
  >([
    {
      id: 'welcome',
      role: 'assistant',
      content:
        'I have analyzed this recording with Gemini 3.5 Flash Lite. You can ask any question about the methodology, arguments, slides, or statements, and I will cite exact timestamps.',
      timestamp: '00:00',
    },
  ]);
  const [chatInput, setChatInput] = useState('');
  const [isChatLoading, setIsChatLoading] = useState(false);
  const chatBottomRef = useRef<HTMLDivElement>(null);

  // Load notes, bookmarks, flashcards, and graph
  useEffect(() => {
    fetchNotes(analysis.file_id).then(setNotes).catch(() => {});
    fetchBookmarks(analysis.file_id).then(setBookmarks).catch(() => {});
    fetchFlashcards(analysis.file_id).then(setFlashcards).catch(() => {});
    fetchKnowledgeGraph().then(setGraphData).catch(() => {});
  }, [analysis.file_id]);

  useEffect(() => {
    if (activeTab === 'qa') {
      chatBottomRef.current?.scrollIntoView({ behavior: 'smooth' });
    }
  }, [chatMessages, isChatLoading, activeTab]);

  // Synchronized seek handler
  const handleSeek = (seconds: number) => {
    playerRef.current?.seekTo(seconds);
    setCurrentTime(seconds);
  };

  // Cross-video search: jump to the match timestamp when the workspace
  // opens from a search result. The player queues the seek (pendingSeek)
  // if its media is not loaded yet, so one call on mount is enough.
  useEffect(() => {
    if (initialSeekSeconds == null) return;
    handleSeek(initialSeekSeconds);
    onInitialSeekConsumed?.();
    // Runs when a new project (or a new pending seek) arrives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysis.file_id, initialSeekSeconds]);

  // --- Focused views: chapter detail, takeaway context, fullscreen map ---
  const [selectedChapterIdx, setSelectedChapterIdx] = useState<number | null>(null);
  const [takeawayCtx, setTakeawayCtx] = useState<{ takeaway: KeyTakeaway; index: number } | null>(null);
  const [isMapFullscreen, setIsMapFullscreen] = useState(false);

  // Quiz for the chapter detail view — fetched lazily the first time a
  // chapter is opened, then cached (questions carry timestamps, so they
  // can be filtered to the chapter).
  const [chapterQuiz, setChapterQuiz] = useState<Quiz | null>(null);
  const [chapterQuizLoading, setChapterQuizLoading] = useState(false);
  const chapterQuizCheckedRef = useRef(false);

  const chapterIndexForSeconds = (seconds: number): number => {
    const idx = analysis.chapters.findIndex(
      (c) => seconds >= c.start_time && seconds < c.end_time
    );
    if (idx >= 0) return idx;
    // Past the last chapter's end (or before the first start): nearest.
    let best = 0;
    let bestDist = Infinity;
    analysis.chapters.forEach((c, i) => {
      const d = Math.min(Math.abs(seconds - c.start_time), Math.abs(seconds - c.end_time));
      if (d < bestDist) {
        bestDist = d;
        best = i;
      }
    });
    return best;
  };

  const openChapter = (idx: number) => {
    setTakeawayCtx(null);
    setSelectedChapterIdx(idx);
    if (!chapterQuizCheckedRef.current && analysis.file_id !== 'demo_presentation') {
      chapterQuizCheckedRef.current = true;
      setChapterQuizLoading(true);
      fetchQuiz(analysis.file_id)
        .then((q) => setChapterQuiz(q))
        .catch(() => setChapterQuiz(null))
        .finally(() => setChapterQuizLoading(false));
    }
  };

  const openChapterAt = (seconds: number) => openChapter(chapterIndexForSeconds(seconds));

  // 3D Map node click: chapter nodes open the chapter detail view,
  // anything with a timestamp seeks the video.
  const handleMapNodeSelect = (node: KnowledgeGraphNode) => {
    if (node.type === 'chapter' && node.timestamp) {
      openChapterAt(parseTimestamp(node.timestamp));
    } else if (node.timestamp) {
      handleSeek(parseTimestamp(node.timestamp));
    }
  };

  // Active chapter node id, so the 3D map can pulse it as playback moves.
  const activeMapNodeId = useMemo(() => {
    const active = analysis.chapters.find(
      (c) => currentTime >= c.start_time && currentTime < c.end_time
    );
    if (!active) return undefined;
    const node = graphData.nodes.find(
      (n) => n.type === 'chapter' && n.timestamp === (active.start_time_formatted || formatTimestamp(active.start_time))
    );
    return node?.id;
  }, [currentTime, analysis.chapters, graphData.nodes]);

  // Escape closes the fullscreen map overlay.
  useEffect(() => {
    if (!isMapFullscreen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setIsMapFullscreen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isMapFullscreen]);

  // Expand/collapse for long chapter summaries + long transcript blocks.
  const [expandedChapters, setExpandedChapters] = useState<Set<number>>(new Set());
  const toggleChapterExpanded = (idx: number) => {
    setExpandedChapters((prev) => {
      const next = new Set(prev);
      if (next.has(idx)) next.delete(idx);
      else next.add(idx);
      return next;
    });
  };
  const [transcriptExpanded, setTranscriptExpanded] = useState(false);

  // Watched progress (cheap transform-only bar, no layout thrash).
  const watchProgress =
    analysis.duration_seconds > 0
      ? Math.min(Math.max(currentTime / analysis.duration_seconds, 0), 1)
      : 0;

  const handleSaveBookmark = async () => {
    const currentChapter = analysis.chapters.find(
      (c) => currentTime >= c.start_time && currentTime <= c.end_time
    );
    const label = currentChapter ? currentChapter.title : `Bookmark at ${formatTimestamp(currentTime)}`;
    try {
      const bm = await createBookmark(analysis.file_id, label, currentTime, formatTimestamp(currentTime));
      setBookmarks((prev) => [...prev, bm]);
    } catch (err) {
      console.error('Failed to create bookmark:', err);
    }
  };

  const handleSaveNote = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newNoteTitle.trim() || !newNoteContent.trim()) return;

    try {
      const note = await createNote(
        analysis.file_id,
        newNoteTitle.trim(),
        newNoteContent.trim(),
        currentTime,
        formatTimestamp(currentTime)
      );
      setNotes((prev) => [note, ...prev]);
      setNewNoteTitle('');
      setNewNoteContent('');
      setIsAddingNote(false);
    } catch (err) {
      console.error('Failed to save note:', err);
    }
  };

  const handleChatSend = async (queryText?: string) => {
    const q = (queryText || chatInput).trim();
    if (!q || isChatLoading) return;

    if (!hasApiKey && analysis.file_id !== 'demo_presentation') {
      onOpenSettings();
      return;
    }

    const userMsg = {
      id: Date.now().toString(),
      role: 'user' as const,
      content: q,
      timestamp: formatTimestamp(currentTime),
    };

    setChatMessages((prev) => [...prev, userMsg]);
    setChatInput('');
    setIsChatLoading(true);

    try {
      const history = chatMessages
        .filter((m) => m.id !== 'welcome')
        .map((m) => ({ role: m.role, content: m.content }));

      const res = await askMediaQuestion(analysis.file_id, q, history);

      const aiMsg = {
        id: (Date.now() + 1).toString(),
        role: 'assistant' as const,
        content: res.answer,
        citations: res.citations || [],
        timestamp: formatTimestamp(currentTime),
      };

      setChatMessages((prev) => [...prev, aiMsg]);
    } catch (err: any) {
      const errMsg = {
        id: (Date.now() + 1).toString(),
        role: 'assistant' as const,
        content: `Error: ${err.message || 'Unable to retrieve answer. Check Gemini API key.'}`,
        timestamp: formatTimestamp(currentTime),
      };
      setChatMessages((prev) => [...prev, errMsg]);
    } finally {
      setIsChatLoading(false);
    }
  };

  const filteredTranscript = transcriptSearch.trim()
    ? analysis.transcript.filter(
        (t) =>
          t.text.toLowerCase().includes(transcriptSearch.toLowerCase()) ||
          (t.speaker && t.speaker.toLowerCase().includes(transcriptSearch.toLowerCase()))
      )
    : analysis.transcript;

  const tabs: {
    id: 'chapters' | 'transcript' | 'qa' | 'quiz' | 'flashcards' | 'exam' | 'map' | 'notes' | 'mindmap';
    label: string;
    count?: number;
    desc: string;
  }[] = [
    { id: 'chapters' as const, label: 'Chapters', count: analysis.chapters.length, desc: 'Jump to any part of the video' },
    { id: 'transcript' as const, label: 'Transcript', count: analysis.transcript.length, desc: 'Search every spoken word' },
    { id: 'qa' as const, label: 'Q&A', desc: 'Ask anything, get timestamped answers' },
    { id: 'quiz' as const, label: 'Quiz', desc: 'Test yourself on this video' },
    { id: 'flashcards' as const, label: 'Flashcards', count: flashcards.length, desc: 'Flip through key points as Q&A cards' },
    { id: 'exam' as const, label: 'Exam Mode', count: examQuestions?.length, desc: 'Likely exam questions, answers hidden until you tap' },
    { id: 'map' as const, label: '3D Map', desc: 'Explore the knowledge topology' },
    { id: 'notes' as const, label: 'Notes', count: notes.length + bookmarks.length, desc: 'Your notes and timestamp bookmarks' },
    { id: 'mindmap' as const, label: 'Mind-map', desc: 'See the whole lecture as a branching map, or explore how its concepts connect in the concept graph' },
  ];
  const activeTabDef = tabs.find((t) => t.id === activeTab) ?? tabs[0];

  // Localized display: show the translation only when it exists for the
  // currently selected language; otherwise fall back to English.
  const showLocalized =
    summaryLanguage !== 'en' &&
    localizedLanguage === summaryLanguage &&
    Boolean(localizedSummary);
  const displaySummary = showLocalized
    ? localizedSummary!
    : analysis.executive_summary || analysis.overview;
  const showLocalizedTakeaways =
    summaryLanguage !== 'en' &&
    localizedLanguage === summaryLanguage &&
    Boolean(localizedTakeaways && localizedTakeaways.length > 0);
  const displayedTakeaways: (string | KeyTakeaway)[] = showLocalizedTakeaways
    ? localizedTakeaways!
    : analysis.key_takeaways || [];
  const revisedCount = displayedTakeaways.filter((_, i) => revisedIndices.has(i)).length;

  // Batch 3 — Audio summary: what the Listen buttons read aloud.
  // When the summary is localized, read the LOCALIZED text (audio must
  // match the visible text); otherwise the short TL;DR when present, else
  // the displayed executive summary. Never the whole transcript.
  const summaryAudioText = showLocalized
    ? displaySummary
    : analysis.tldr_short && analysis.tldr_short.trim()
      ? analysis.tldr_short
      : displaySummary;
  // Exam note: flattened to plain spoken text (definitions, concepts,
  // formulas, must-remember points, likely questions with answers).
  const examNoteAudioText = useMemo(() => {
    if (!examNote) return '';
    const parts: string[] = [];
    examNote.definitions.forEach((d) => parts.push(`${d.term}: ${d.definition}`));
    examNote.concepts.forEach((c) => parts.push(`${c.title}: ${c.explanation}`));
    examNote.formulas.forEach((f) => parts.push(f));
    examNote.must_remember.forEach((m) => parts.push(m));
    examNote.likely_questions.forEach((q, i) =>
      parts.push(`Question ${i + 1}: ${q.question} Answer: ${q.answer}`)
    );
    return parts.join(' ');
  }, [examNote]);

  return (
    <div className="space-y-6 p-4 sm:p-6 max-w-7xl mx-auto text-left">
      {/* 1. Top Breadcrumb & Metadata Bar */}
      <div className="flex flex-wrap items-center justify-between gap-4 pb-4 border-b border-neutral-300">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBack}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-sm bg-white hover:bg-neutral-100 border border-neutral-300 text-xs font-mono text-neutral-600 hover:text-neutral-950 transition-colors"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>Workspace</span>
          </button>
          <div className="h-4 w-[1px] bg-neutral-300" />
          <div>
            <h2 className="text-sm font-bold text-neutral-950 truncate max-w-sm sm:max-w-md">
              {analysis.title}
            </h2>
            <div className="flex items-center gap-3 text-[10px] font-mono text-neutral-500 mt-0.5">
              <span>{analysis.duration_formatted}</span>
              <span>·</span>
              <span className="uppercase">{analysis.media_type}</span>
              {analysis.selected_model && (
                <>
                  <span>·</span>
                  <span className="text-neutral-950 font-semibold">{analysis.selected_model}</span>
                </>
              )}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleSaveBookmark}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-sm bg-white hover:bg-neutral-100 border border-neutral-300 text-xs font-mono text-neutral-950 transition-colors"
            title="Bookmark Current Video Timestamp"
          >
            <BookmarkIcon className="w-3.5 h-3.5 text-neutral-950" />
            <span>Bookmark [{formatTimestamp(currentTime)}]</span>
          </button>
        </div>
      </div>

      {/* 2. Video Player in a Bordered Frame */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
        <div className="lg:col-span-8 space-y-4">
          {/* Bordered Frame for Video Player */}
          <div className="p-3 bg-white border border-neutral-300 rounded-sm">
            <VideoPlayer
              ref={playerRef}
              src={analysis.source_url || getMediaStreamUrl(analysis.file_id)}
              mediaType={analysis.media_type}
              title={analysis.title}
              onTimeUpdate={(t) => setCurrentTime(t)}
            />
            {/* Watched progress — transform-only bar (cheap at 120Hz) */}
            <div className="mt-3">
              <div
                className="h-1 bg-neutral-200 rounded-full overflow-hidden cursor-pointer"
                role="progressbar"
                aria-valuenow={Math.round(watchProgress * 100)}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label="Watched progress"
                title="Watched progress — click to jump"
                onClick={(e) => {
                  const rect = e.currentTarget.getBoundingClientRect();
                  const frac = (e.clientX - rect.left) / rect.width;
                  handleSeek(frac * analysis.duration_seconds);
                }}
              >
                <div
                  className="h-full w-full bg-neutral-950 origin-left transition-transform duration-150 ease-linear"
                  style={{ transform: `scaleX(${watchProgress})` }}
                />
              </div>
              <div className="flex items-center justify-between text-[10px] font-mono text-neutral-500 mt-1">
                <span>{formatTimestamp(currentTime)} / {analysis.duration_formatted}</span>
                <span>{Math.round(watchProgress * 100)}% watched</span>
              </div>
            </div>
          </div>

          {/* 3D Spatial Timeline */}
          <SpatialTimeline3D
            chapters={analysis.chapters}
            currentTime={currentTime}
            duration={analysis.duration_seconds}
            onSelectChapter={openChapterAt}
            className="w-full h-80"
          />

          {/* Promoted Tab Navigation — sticky pill buttons, active tab filled dark */}
          <div className="sticky top-[53px] z-10 -mx-1 px-1 pt-2 pb-3 bg-[#f1f1ef] border-b border-neutral-300">
            <div className="flex flex-wrap items-center gap-2">
              {tabs.map((t) => {
                const isActive = activeTab === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setActiveTab(t.id)}
                    aria-current={isActive || undefined}
                    className={`flex items-center gap-2 px-4 py-2 rounded-full text-sm font-bold transition-colors ${
                      isActive
                        ? 'bg-neutral-950 text-white shadow-sm'
                        : 'bg-white text-neutral-600 border border-neutral-300 hover:border-neutral-950 hover:text-neutral-950'
                    }`}
                  >
                    <span>{t.label}</span>
                    {typeof t.count === 'number' && (
                      <span
                        className={`rounded-full px-1.5 py-px text-[10px] font-mono font-semibold ${
                          isActive ? 'bg-white/20 text-white' : 'bg-neutral-100 text-neutral-600'
                        }`}
                      >
                        {t.count}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
            <p className="mt-2.5 text-[11px] font-mono text-neutral-500">
              <span className="text-neutral-950 font-semibold">{activeTabDef.label}</span>
              <span> — {activeTabDef.desc}</span>
            </p>
          </div>

          {/* Underlined Text Tab Panels */}
          <div className="p-6 bg-white border border-neutral-300 rounded-sm min-h-[360px]">
            {/* Tab 1: Chapters */}
            {activeTab === 'chapters' && (
              <div className="space-y-3">
                {analysis.chapters.map((ch, idx) => {
                  const isActive = currentTime >= ch.start_time && currentTime < ch.end_time;
                  const isExpanded = expandedChapters.has(idx);
                  const isLongSummary = ch.summary.length > 220;
                  return (
                    <div
                      key={idx}
                      onClick={() => openChapter(idx)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          openChapter(idx);
                        }
                      }}
                      title="Click to open chapter detail"
                      className={`group p-4 rounded-sm border cursor-pointer transition-colors ${
                        isActive
                          ? 'border-neutral-950 bg-neutral-50 ring-1 ring-neutral-950'
                          : 'border-neutral-200 hover:border-neutral-950 hover:bg-neutral-50 bg-white'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-3 mb-1.5">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="text-[10px] font-mono text-neutral-400 shrink-0">
                            CH {String(idx + 1).padStart(2, '0')}
                          </span>
                          <span className="text-xs font-bold text-neutral-950 line-clamp-1">
                            {ch.title}
                          </span>
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <span className="font-mono text-[11px] text-neutral-400 opacity-0 group-hover:opacity-100 transition-opacity">
                            Details →
                          </span>
                          <span
                            className={`font-mono text-[11px] px-2 py-0.5 rounded-sm border ${
                              isActive
                                ? 'bg-neutral-950 text-white border-neutral-950 font-medium'
                                : 'bg-neutral-100 text-neutral-700 border-neutral-300 group-hover:border-neutral-950'
                            }`}
                          >
                            [{ch.start_time_formatted || formatTimestamp(ch.start_time)}]
                          </span>
                        </div>
                      </div>
                      <p
                        className={`text-xs text-neutral-600 leading-relaxed transition-[max-height] duration-300 ease-in-out overflow-hidden ${
                          isLongSummary && !isExpanded ? 'line-clamp-3' : ''
                        }`}
                      >
                        {ch.summary}
                      </p>
                      {isLongSummary && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            toggleChapterExpanded(idx);
                          }}
                          className="mt-1.5 text-[11px] font-mono text-neutral-500 hover:text-neutral-950 hover:underline cursor-pointer"
                        >
                          {isExpanded ? 'Show less ↑' : 'Read more ↓'}
                        </button>
                      )}
                      <DoubtButton
                        projectId={analysis.file_id}
                        text={`${ch.title}: ${ch.summary}`}
                        timestampSeconds={ch.start_time}
                        className="mt-2"
                      />

                      {ch.key_moments && ch.key_moments.length > 0 && (
                        <div className="mt-2.5 pt-2 border-t border-neutral-200 flex flex-wrap gap-2 text-[10px] font-mono text-neutral-500">
                          {ch.key_moments.map((km, kmIdx) => (
                            <span key={kmIdx} className="bg-neutral-50 px-2 py-0.5 rounded-sm border border-neutral-200 group-hover:bg-white transition-colors">
                              • {km}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {/* Tab 2: Transcript */}
            {activeTab === 'transcript' && (
              <div className="space-y-4">
                <div className="relative">
                  <Search className="w-3.5 h-3.5 text-neutral-400 absolute left-3 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={transcriptSearch}
                    onChange={(e) => setTranscriptSearch(e.target.value)}
                    placeholder="Filter dialogue by text or speaker..."
                    className="w-full pl-9 pr-3 py-2 bg-white border border-neutral-300 rounded-sm text-xs text-neutral-950 placeholder:text-neutral-400 focus:outline-none focus:border-neutral-950 font-mono"
                  />
                </div>

                <div
                  className={`space-y-2 overflow-y-auto pr-1 transition-[max-height] duration-300 ease-in-out ${
                    transcriptExpanded ? 'max-h-[2400px]' : 'max-h-[500px]'
                  }`}
                >
                  {filteredTranscript.length === 0 ? (
                    <p className="text-xs text-neutral-500 text-center py-8 font-mono">
                      No dialogue segments match search query.
                    </p>
                  ) : (
                    filteredTranscript.map((t, idx) => {
                      const isActive = currentTime >= t.start_time && currentTime <= t.end_time;
                      return (
                        <div
                          key={idx}
                          onClick={() => handleSeek(t.start_time)}
                          title="Click to jump to this moment"
                          className={`group p-3 rounded-sm border cursor-pointer transition-colors ${
                            isActive
                              ? 'border-neutral-950 bg-neutral-50 ring-1 ring-neutral-950'
                              : 'border-neutral-200 hover:border-neutral-950 hover:bg-neutral-100 bg-white'
                          }`}
                        >
                          <div className="flex items-center justify-between text-[10px] font-mono mb-1">
                            <span className="text-neutral-950 font-semibold">{t.speaker || 'Speaker'}</span>
                            <span className="flex items-center gap-2">
                              <span className="text-neutral-400 opacity-0 group-hover:opacity-100 transition-opacity">
                                Jump to moment →
                              </span>
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handleSeek(t.start_time);
                                }}
                                className="text-neutral-700 hover:text-neutral-950 font-mono text-[10px] hover:underline cursor-pointer"
                              >
                                [{t.start_time_formatted || formatTimestamp(t.start_time)}]
                              </button>
                            </span>
                          </div>
                          <p className="text-xs text-neutral-800 leading-relaxed font-sans">{t.text}</p>
                          <DoubtButton
                            projectId={analysis.file_id}
                            text={t.text}
                            timestampSeconds={t.start_time}
                            className="mt-2"
                          />
                        </div>
                      );
                    })
                  )}
                </div>
                {filteredTranscript.length > 8 && (
                  <button
                    type="button"
                    onClick={() => setTranscriptExpanded((v) => !v)}
                    className="w-full py-2 rounded-sm border border-neutral-300 bg-white hover:border-neutral-950 hover:bg-neutral-50 text-[11px] font-mono text-neutral-600 hover:text-neutral-950 transition-colors cursor-pointer"
                  >
                    {transcriptExpanded
                      ? 'Collapse transcript ↑'
                      : `Show full transcript (${filteredTranscript.length} lines) ↓`}
                  </button>
                )}
              </div>
            )}

            {/* Tab 3: Q&A */}
            {activeTab === 'qa' && (
              <div className="space-y-4">
                <div className="space-y-3 max-h-[460px] overflow-y-auto pr-1">
                  {chatMessages.map((m) => (
                    <div
                      key={m.id}
                      className={`p-3.5 rounded-sm text-xs space-y-1.5 ${
                        m.role === 'user'
                          ? 'bg-neutral-100 border border-neutral-300 ml-6'
                          : 'bg-neutral-50 border border-neutral-200 mr-4'
                      }`}
                    >
                      <div className="flex items-center justify-between text-[10px] font-mono text-neutral-500">
                        <span className="font-semibold text-neutral-950">
                          {m.role === 'assistant' ? 'VYORA Intelligence' : 'You'}
                        </span>
                        <span>{m.timestamp}</span>
                      </div>
                      <p className="text-neutral-900 leading-relaxed whitespace-pre-line">{m.content}</p>

                      {/* Clickable Citations [MM:SS] */}
                      {m.citations && m.citations.length > 0 && (
                        <div className="pt-2 border-t border-neutral-200 flex flex-wrap gap-1.5">
                          {m.citations.map((c, cIdx) => (
                            <button
                              key={cIdx}
                              type="button"
                              onClick={() => handleSeek(c.seconds || parseTimestamp(c.formatted))}
                              className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-white hover:bg-neutral-100 border border-neutral-300 text-[10px] font-mono text-neutral-900 transition-colors"
                            >
                              <Play className="w-2.5 h-2.5 fill-current text-neutral-950" />
                              <span>[{c.formatted}]</span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                  {isChatLoading && (
                    <div className="p-3 rounded-sm bg-neutral-50 border border-neutral-200 text-xs text-neutral-500 flex items-center gap-2 font-mono">
                      <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
                      <span>Synthesizing answer from media context...</span>
                    </div>
                  )}
                  <div ref={chatBottomRef} />
                </div>

                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    handleChatSend();
                  }}
                  className="pt-2 border-t border-neutral-200 relative flex items-center gap-2"
                >
                  <input
                    type="text"
                    value={chatInput}
                    onChange={(e) => setChatInput(e.target.value)}
                    placeholder="Ask any question about the recording..."
                    className="flex-1 px-3 py-2 bg-white border border-neutral-300 rounded-sm text-xs text-neutral-950 placeholder:text-neutral-400 focus:outline-none focus:border-neutral-950 font-mono"
                  />
                  <button
                    type="submit"
                    disabled={!chatInput.trim() || isChatLoading}
                    className="px-4 py-2 rounded-sm bg-neutral-950 hover:bg-neutral-800 text-white text-xs font-mono font-medium disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                  >
                    <span>Send</span>
                  </button>
                </form>
              </div>
            )}

            {/* Tab 3b: Quiz */}
            {activeTab === 'quiz' && (
              <QuizPanel
                fileId={analysis.file_id}
                hasApiKey={hasApiKey}
                onSeek={handleSeek}
                onOpenSettings={onOpenSettings}
              />
            )}

            {/* Tab 3c: Flashcards (Batch 2 feature 3: KEYS -> FLASHCARD) */}
            {activeTab === 'flashcards' && (
              <FlashcardsPanel
                cards={flashcards}
                onDelete={handleDeleteFlashcard}
                onSeek={handleSeek}
                isPreparing={isPreparing('flashcards')}
              />
            )}

            {/* Tab 3c: Exam Mode */}
            {activeTab === 'exam' && (
              <ExamMode
                questions={examQuestions}
                questionsLanguage={examQuestionsLanguage}
                languageLabel={examQuestionsLanguage}
                isGenerating={isGeneratingExamQuestions}
                isPreparing={isPreparing('exam_questions')}
                preparationFailed={preparationFailed('exam_questions')}
                onRetryPreparation={retryPreparation}
                error={examQuestionsError}
                onGenerate={() => handleGenerateExamQuestions(summaryLanguage)}
                onSeek={handleExamQuestionSeek}
              />
            )}

            {/* Tab 4: 3D Map */}
            {activeTab === 'map' && (
              <div className="space-y-3">
                <div className="text-xs font-mono text-neutral-500 flex items-center justify-between gap-3">
                  <span>Interactive knowledge topology manifold</span>
                  <span className="flex items-center gap-3">
                    <span>{graphData.nodes.length} nodes · {graphData.links.length} relational links</span>
                    <button
                      type="button"
                      onClick={() => setIsMapFullscreen(true)}
                      className="flex items-center gap-1.5 px-2.5 py-1 rounded-sm bg-white border border-neutral-300 text-neutral-950 hover:border-neutral-950 hover:bg-neutral-50 text-[11px] font-mono font-medium transition-colors cursor-pointer"
                    >
                      <Maximize2 className="w-3 h-3" />
                      <span>Full-screen</span>
                    </button>
                  </span>
                </div>
                <div className="rounded-sm border border-neutral-300 overflow-hidden bg-white">
                  <KnowledgeMap3D
                    nodes={graphData.nodes}
                    links={graphData.links}
                    onSelectNode={handleMapNodeSelect}
                    activeNodeId={activeMapNodeId}
                    className="w-full h-[440px]"
                  />
                </div>
              </div>
            )}

            {/* Tab: Mind-map (Batch 3 feature 3) — branching tree of the lecture */}
            {activeTab === 'mindmap' && (
              <div className="space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h3 className="text-sm font-bold text-neutral-950">Mind-map</h3>
                    <p className="text-xs text-neutral-500 mt-0.5">
                      The whole lecture as a branching map — central topic, main concepts, sub-points.
                    </p>
                  </div>
                  {mindmap && (
                    <div className="flex items-center gap-2 shrink-0">
                      <span className="text-[10px] font-mono text-neutral-400">
                        in {getSummaryLanguageLabel(mindmapLanguage)}
                      </span>
                      <button
                        type="button"
                        onClick={() => handleGenerateMindMap(summaryLanguage)}
                        disabled={isGeneratingMindMap}
                        className="px-2.5 py-1 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-[11px] font-mono font-medium disabled:opacity-50 transition-colors cursor-pointer"
                      >
                        Regenerate
                      </button>
                    </div>
                  )}
                </div>

                {/* View toggle: existing mind-map | interactive concept
                    graph (step 4). Mind-map stays the default view. */}
                <div className="flex items-center gap-1.5" role="tablist" aria-label="Map view">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={mapView === 'mindmap'}
                    onClick={() => setMapView('mindmap')}
                    className={`px-3 py-1.5 rounded-sm border text-[11px] font-mono font-medium transition-colors cursor-pointer ${
                      mapView === 'mindmap'
                        ? 'bg-neutral-950 text-white border-neutral-950'
                        : 'bg-white text-neutral-950 border-neutral-300 hover:border-neutral-950'
                    }`}
                  >
                    Mind-map
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={mapView === 'concept'}
                    onClick={() => setMapView('concept')}
                    className={`px-3 py-1.5 rounded-sm border text-[11px] font-mono font-medium transition-colors cursor-pointer ${
                      mapView === 'concept'
                        ? 'bg-neutral-950 text-white border-neutral-950'
                        : 'bg-white text-neutral-950 border-neutral-300 hover:border-neutral-950'
                    }`}
                  >
                    Concept graph
                    {isPreparing('concept_graph') && !conceptGraph ? ' · preparing…' : ''}
                  </button>
                </div>

                {mapView === 'mindmap' ? (
                  <>
                {mindmap && !isGeneratingMindMap ? (
                  <MindMapDiagram mindmap={mindmap} onSeek={handleSeek} />
                ) : preparationFailed('mindmap') && !isGeneratingMindMap ? (
                  <div className="space-y-3 py-4">
                    <p className="text-xs text-neutral-600 leading-relaxed">
                      The mind-map could not be prepared automatically. You can retry —
                      the visual map of this lecture will appear here when it is ready.
                    </p>
                    <button
                      type="button"
                      onClick={retryPreparation}
                      className="px-4 py-2 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-xs font-mono font-medium transition-colors cursor-pointer"
                    >
                      Retry preparation
                    </button>
                  </div>
                ) : (
                  <p className="text-xs text-neutral-500 font-mono flex items-center gap-2 py-8">
                    <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
                    <span>
                      {isGeneratingMindMap
                        ? `Generating mind-map in ${getSummaryLanguageLabel(summaryLanguage)}...`
                        : 'Preparing your mind-map — the whole lecture as a branching map. It will appear here automatically.'}
                    </span>
                  </p>
                )}

                {mindmapError && (
                  <p className="text-xs text-rose-600 font-mono">{mindmapError}</p>
                )}
                  </>
                ) : (
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <h3 className="text-sm font-bold text-neutral-950">Concept graph</h3>
                        <p className="text-xs text-neutral-500 mt-0.5">
                          How the lecture&apos;s concepts connect — parents, prerequisites, parts
                          and outcomes. Click any concept to explore it.
                        </p>
                      </div>
                      {conceptGraph && (
                        <div className="flex items-center gap-2 shrink-0">
                          <span className="text-[10px] font-mono text-neutral-400">
                            in {getSummaryLanguageLabel(conceptGraphLanguage)}
                          </span>
                          <button
                            type="button"
                            onClick={() => handleGenerateConceptGraph(summaryLanguage, true)}
                            disabled={isGeneratingConceptGraph}
                            className="px-2.5 py-1 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-[11px] font-mono font-medium disabled:opacity-50 transition-colors cursor-pointer"
                          >
                            {isGeneratingConceptGraph ? 'Regenerating…' : 'Regenerate'}
                          </button>
                        </div>
                      )}
                    </div>

                    {conceptGraph && !isGeneratingConceptGraph ? (
                      <ConceptGraphDiagram graph={conceptGraph} onSeek={handleSeek} />
                    ) : preparationFailed('concept_graph') && !isGeneratingConceptGraph ? (
                      <div className="space-y-3 py-4">
                        <p className="text-xs text-neutral-600 leading-relaxed">
                          The concept graph could not be prepared automatically. You can retry —
                          the connected map of this lecture&apos;s concepts will appear here when
                          it is ready.
                        </p>
                        <button
                          type="button"
                          onClick={retryPreparation}
                          className="px-4 py-2 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-xs font-mono font-medium transition-colors cursor-pointer"
                        >
                          Retry preparation
                        </button>
                      </div>
                    ) : (
                      <p className="text-xs text-neutral-500 font-mono flex items-center gap-2 py-8">
                        <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
                        <span>
                          {isGeneratingConceptGraph
                            ? `Generating concept graph in ${getSummaryLanguageLabel(summaryLanguage)}...`
                            : 'Preparing your concept graph — extracting concepts and how they connect. It will appear here automatically.'}
                        </span>
                      </p>
                    )}

                    {conceptGraphError && (
                      <p className="text-xs text-rose-600 font-mono">{conceptGraphError}</p>
                    )}
                  </div>
                )}
              </div>
            )}

            {/* Tab 5: Notes & Bookmarks */}
            {activeTab === 'notes' && (
              <div className="space-y-6">
                {/* Exam Note — auto-generated, exam-friendly */}
                <div className="rounded-sm bg-neutral-950 text-white p-5 space-y-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <span className="text-[10px] font-mono uppercase tracking-widest text-neutral-400">
                        Exam note
                      </span>
                      <h4 className="text-sm font-bold mt-0.5">Revision-ready summary</h4>
                    </div>
                    {examNote && (
                      <div className="flex items-center gap-2 shrink-0">
                        <span className="text-[10px] font-mono text-neutral-400">
                          in {getSummaryLanguageLabel(examNoteLanguage)}
                        </span>
                        <button
                          type="button"
                          onClick={() => handleGenerateExamNote(summaryLanguage)}
                          disabled={isGeneratingExamNote}
                          className="px-2.5 py-1 rounded-sm bg-white text-neutral-950 hover:bg-neutral-200 text-[11px] font-mono font-medium disabled:opacity-50 transition-colors"
                        >
                          Regenerate
                        </button>
                      </div>
                    )}
                  </div>

                  {isGeneratingExamNote || (!examNote && !preparationFailed('exam_note')) ? (
                    <p className="text-xs text-neutral-300 font-mono flex items-center gap-2">
                      <span className="w-1.5 h-1.5 rounded-full bg-white animate-pulse" />
                      <span>
                        {isGeneratingExamNote
                          ? `Generating exam note in ${getSummaryLanguageLabel(summaryLanguage)}...`
                          : 'Preparing your exam note — key definitions, important concepts, formulas, must-remember points and likely questions will appear here automatically.'}
                      </span>
                    </p>
                  ) : examNote ? (
                    <div className="space-y-4">
                      {/* Batch 3 — Audio summary: reads the whole exam note aloud. */}
                      <AudioPlayer
                        key={`exam-note-${examNoteLanguage || summaryLanguage}-${examNoteAudioText.slice(0, 40)}`}
                        text={examNoteAudioText}
                        label="Listen to exam note"
                        languageCode={examNoteLanguage || summaryLanguage}
                        variant="dark"
                      />
                      {examNote.definitions && examNote.definitions.length > 0 && (
                        <div className="space-y-1.5">
                          <h5 className="text-[11px] font-mono font-semibold uppercase tracking-wider text-neutral-400">
                            Key definitions
                          </h5>
                          <div className="space-y-1.5">
                            {examNote.definitions.map((d, i) => (
                              <p key={i} className="text-xs leading-relaxed text-neutral-300">
                                <span className="font-bold text-white">{d.term} — </span>
                                {d.definition}
                              </p>
                            ))}
                          </div>
                        </div>
                      )}

                      {examNote.concepts && examNote.concepts.length > 0 && (
                        <div className="space-y-1.5">
                          <h5 className="text-[11px] font-mono font-semibold uppercase tracking-wider text-neutral-400">
                            Important concepts
                          </h5>
                          <div className="space-y-3">
                            {examNote.concepts.map((c, i) => (
                              <div
                                key={i}
                                className="flex flex-col gap-2 sm:flex-row sm:items-start sm:gap-3"
                              >
                                <p className="flex-1 min-w-0 text-xs leading-relaxed text-neutral-300">
                                  <span className="font-bold text-white">{c.title} — </span>
                                  {c.explanation}
                                </p>
                                {c.image_data_uri && (
                                  <figure className="w-full shrink-0 sm:w-44">
                                    <img
                                      src={c.image_data_uri}
                                      alt={`AI-generated illustration for ${c.title}`}
                                      loading="lazy"
                                      onError={(e) => {
                                        const figure = e.currentTarget.closest(
                                          'figure'
                                        ) as HTMLElement | null;
                                        if (figure) figure.style.display = 'none';
                                      }}
                                      className="w-full h-auto rounded-sm border border-neutral-800"
                                    />
                                    <figcaption className="mt-1 text-[10px] font-mono text-neutral-400 leading-snug">
                                      {c.title}
                                    </figcaption>
                                  </figure>
                                )}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {examNote.formulas && examNote.formulas.length > 0 && (
                        <div className="space-y-1.5">
                          <h5 className="text-[11px] font-mono font-semibold uppercase tracking-wider text-neutral-400">
                            Formulas &amp; rules
                          </h5>
                          <div className="space-y-1.5">
                            {examNote.formulas.map((f, i) => (
                              <p
                                key={i}
                                className="text-[11px] font-mono leading-relaxed text-neutral-200 bg-white/5 border border-neutral-800 rounded-sm px-2.5 py-1.5"
                              >
                                {f}
                              </p>
                            ))}
                          </div>
                        </div>
                      )}

                      {examNote.must_remember && examNote.must_remember.length > 0 && (
                        <div className="space-y-1.5">
                          <h5 className="text-[11px] font-mono font-semibold uppercase tracking-wider text-neutral-400">
                            Must-remember
                          </h5>
                          <div className="space-y-1">
                            {examNote.must_remember.map((m, i) => (
                              <p key={i} className="text-xs leading-relaxed text-neutral-200">
                                <span className="text-white font-bold">✓ </span>
                                {m}
                              </p>
                            ))}
                          </div>
                        </div>
                      )}

                      {examNote.likely_questions && examNote.likely_questions.length > 0 && (
                        <div className="space-y-1.5">
                          <h5 className="text-[11px] font-mono font-semibold uppercase tracking-wider text-neutral-400">
                            Likely exam questions
                          </h5>
                          <div className="space-y-2.5">
                            {examNote.likely_questions.map((q, i) => (
                              <div key={i} className="pt-2 border-t border-neutral-800 space-y-0.5">
                                <p className="text-xs font-bold text-white leading-relaxed">
                                  Q{i + 1}. {q.question}
                                </p>
                                <p className="text-xs text-neutral-300 leading-relaxed">{q.answer}</p>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="space-y-3">
                      <p className="text-xs text-neutral-300 leading-relaxed">
                        The exam note could not be prepared automatically. You can retry —
                        the crisp exam-ready note will appear here when it is ready.
                      </p>
                      <button
                        type="button"
                        onClick={retryPreparation}
                        className="px-4 py-2 rounded-sm bg-white text-neutral-950 hover:bg-neutral-200 text-xs font-mono font-medium transition-colors"
                      >
                        Retry preparation
                      </button>
                    </div>
                  )}

                  {examNoteError && (
                    <p className="text-xs text-rose-300 font-mono">{examNoteError}</p>
                  )}
                </div>

                <div className="flex items-center justify-between border-b border-neutral-200 pb-3">
                  <span className="text-xs font-mono font-semibold text-neutral-950">
                    NOTES & BOOKMARKS
                  </span>
                  <button
                    type="button"
                    onClick={() => setIsAddingNote(!isAddingNote)}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-sm bg-white hover:bg-neutral-100 border border-neutral-300 text-xs font-mono text-neutral-950 transition-colors"
                  >
                    <Plus className="w-3.5 h-3.5" />
                    <span>{isAddingNote ? 'Cancel' : `Add note at [${formatTimestamp(currentTime)}]`}</span>
                  </button>
                </div>

                {isAddingNote && (
                  <form onSubmit={handleSaveNote} className="p-4 rounded-sm bg-neutral-50 border border-neutral-300 space-y-3">
                    <input
                      type="text"
                      value={newNoteTitle}
                      onChange={(e) => setNewNoteTitle(e.target.value)}
                      placeholder="Note headline..."
                      className="w-full px-3 py-1.5 bg-white border border-neutral-300 rounded-sm text-xs text-neutral-950 placeholder:text-neutral-400 focus:outline-none focus:border-neutral-950 font-mono"
                    />
                    <textarea
                      rows={3}
                      value={newNoteContent}
                      onChange={(e) => setNewNoteContent(e.target.value)}
                      placeholder="Observations, citations or thoughts..."
                      className="w-full px-3 py-1.5 bg-white border border-neutral-300 rounded-sm text-xs text-neutral-950 placeholder:text-neutral-400 focus:outline-none focus:border-neutral-950 resize-none font-mono"
                    />
                    <button
                      type="submit"
                      className="px-4 py-1.5 rounded-sm bg-neutral-950 text-white hover:bg-neutral-800 text-xs font-medium font-mono transition-all"
                    >
                      Save note
                    </button>
                  </form>
                )}

                {/* Notes List */}
                <div className="space-y-3">
                  <div className="text-xs font-mono font-medium text-neutral-500 uppercase tracking-wider">
                    Recorded notes ({notes.length})
                  </div>
                  {notes.length === 0 ? (
                    <p className="text-xs text-neutral-400 font-mono">No notes recorded yet.</p>
                  ) : (
                    notes.map((n) => (
                      <div
                        key={n.id}
                        onClick={() => handleSeek(n.timestamp_seconds || 0)}
                        className="p-3 rounded-sm bg-white border border-neutral-300 hover:border-neutral-950 cursor-pointer space-y-1"
                      >
                        <div className="flex items-center justify-between text-xs">
                          <span className="font-bold text-neutral-950">{n.title}</span>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              handleSeek(n.timestamp_seconds || 0);
                            }}
                            className="text-[11px] font-mono text-neutral-700 hover:underline"
                          >
                            [{n.timestamp_formatted}]
                          </button>
                        </div>
                        <p className="text-xs text-neutral-600 leading-relaxed">{n.content}</p>
                      </div>
                    ))
                  )}
                </div>

                {/* Bookmarks List */}
                <div className="space-y-3 pt-4 border-t border-neutral-200">
                  <div className="text-xs font-mono font-medium text-neutral-500 uppercase tracking-wider">
                    Timestamp bookmarks ({bookmarks.length})
                  </div>
                  {bookmarks.length === 0 ? (
                    <p className="text-xs text-neutral-400 font-mono">No bookmarks added yet.</p>
                  ) : (
                    bookmarks.map((bm) => (
                      <div
                        key={bm.id}
                        onClick={() => handleSeek(bm.timestamp_seconds)}
                        className="p-3 rounded-sm bg-white border border-neutral-300 hover:border-neutral-950 cursor-pointer flex items-center justify-between text-xs"
                      >
                        <span className="font-bold text-neutral-950 truncate max-w-[240px]">{bm.label}</span>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleSeek(bm.timestamp_seconds);
                          }}
                          className="font-mono text-[11px] text-neutral-700 hover:underline px-2 py-0.5 rounded-sm bg-neutral-100 border border-neutral-200"
                        >
                          [{bm.timestamp_formatted}]
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right Column: Executive Summary & Action Items Card (4 cols) */}
        <div className="lg:col-span-4 space-y-4">
          <div className="bg-white border border-neutral-300 rounded-sm p-6 space-y-4">
            {/* TL;DR */}
            {(analysis.tldr_one_line || analysis.tldr_short) && (
              <div className="pb-4 border-b border-neutral-200 space-y-1">
                <span className="text-[10px] font-mono uppercase tracking-widest text-neutral-500">
                  TL;DR
                </span>
                {analysis.tldr_one_line && (
                  <p className="text-xs font-bold text-neutral-950 leading-relaxed">
                    {analysis.tldr_one_line}
                  </p>
                )}
                {analysis.tldr_short && (
                  <p className="text-xs text-neutral-600 leading-relaxed">{analysis.tldr_short}</p>
                )}
              </div>
            )}

            <div>
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-mono uppercase tracking-widest text-neutral-500">
                  COGNITIVE SYNTHESIS
                </span>
                {analysis.sentiment_and_tone && (
                  <span className="text-[10px] font-mono text-neutral-400">
                    TONE: {typeof analysis.sentiment_and_tone === 'object' ? analysis.sentiment_and_tone.overall : 'Analytical'}
                  </span>
                )}
              </div>
              <div className="flex items-center justify-between gap-2 mt-1">
                <h3 className="text-sm font-bold text-neutral-950 mt-1 font-sans">Executive summary</h3>
                <LanguagePicker onChange={handleSummaryLanguageChange} />
              </div>
              {showLocalized && (
                <p className="text-[10px] font-mono text-neutral-500 mt-1">
                  Summary in {getSummaryLanguageLabel(summaryLanguage)}
                </p>
              )}
              {isLocalizing ? (
                <p className="text-xs text-neutral-500 leading-relaxed mt-2 font-mono flex items-center gap-2">
                  <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 animate-pulse" />
                  <span>Translating summary to {getSummaryLanguageLabel(summaryLanguage)}...</span>
                </p>
              ) : (
                <p className="text-xs text-neutral-600 leading-relaxed mt-2 whitespace-pre-line font-normal">
                  {displaySummary}
                </p>
              )}
              {/* Batch 3 — Audio summary: reads the localized summary when shown, else the TL;DR. */}
              {!isLocalizing && (
                <AudioPlayer
                  key={`summary-${summaryLanguage}-${summaryAudioText.slice(0, 40)}`}
                  text={summaryAudioText}
                  languageCode={summaryLanguage}
                  className="mt-3"
                />
              )}
            </div>

            {/* Simple words */}
            {analysis.simple_summary && (
              <div className="pt-4 border-t border-neutral-200 space-y-1.5">
                <h4 className="text-[11px] font-mono font-semibold text-neutral-950 uppercase tracking-wider">
                  Simple words
                </h4>
                <p className="text-xs text-neutral-600 leading-relaxed whitespace-pre-line">
                  {analysis.simple_summary}
                </p>
              </div>
            )}

            {/* Key Takeaways */}
            {displayedTakeaways.length > 0 && (
              <div className="pt-4 border-t border-neutral-200 space-y-2.5">
                <div className="flex items-center justify-between">
                  <h4 className="text-[11px] font-mono font-semibold text-neutral-950 uppercase tracking-wider">
                    Key takeaways
                  </h4>
                  <span className="text-[10px] font-mono text-neutral-500">
                    {revisedCount}/{displayedTakeaways.length} revised
                  </span>
                </div>
                <div className="space-y-1.5">
                  {displayedTakeaways.map((k, idx) => {
                    const item: KeyTakeaway = typeof k === 'string' ? { text: k } : k;
                    const isObject = typeof k !== 'string';
                    const isRevised = revisedIndices.has(idx);
                    const hasTimestamp = typeof item.timestamp_seconds === 'number';
                    const isMustRemember = item.priority === 'must-remember';
                    return (
                      <div key={idx} className="text-xs text-neutral-700 group">
                        <div className="flex items-start gap-2">
                        <input
                          type="checkbox"
                          checked={isRevised}
                          onChange={() => toggleRevised(idx)}
                          aria-label={`Mark takeaway ${idx + 1} as revised`}
                          className="mt-0.5 shrink-0 accent-neutral-950 cursor-pointer"
                        />
                        <div className={`flex-1 min-w-0 ${isRevised ? 'opacity-50' : ''}`}>
                          <div className="flex items-start gap-1.5 flex-wrap">
                            {isObject && item.priority && (
                              <span
                                className={`shrink-0 px-1.5 py-px rounded-sm text-[9px] font-mono uppercase tracking-wide border ${
                                  isMustRemember
                                    ? 'bg-neutral-950 text-white border-neutral-950'
                                    : 'bg-white text-neutral-600 border-neutral-300'
                                }`}
                              >
                                {isMustRemember ? 'Must-remember' : 'Good-to-know'}
                              </span>
                            )}
                            <button
                              type="button"
                              onClick={() => setTakeawayCtx({ takeaway: item, index: idx })}
                              title="Click to see where this came from"
                              className={`text-left hover:underline hover:text-neutral-950 cursor-pointer ${isRevised ? 'line-through' : ''}`}
                            >
                              {item.text}
                            </button>
                            {hasTimestamp && (
                              <button
                                type="button"
                                onClick={() => handleSeek(item.timestamp_seconds!)}
                                title="Jump straight to this moment"
                                className="font-mono text-[10px] text-neutral-500 hover:text-neutral-950 hover:underline shrink-0 cursor-pointer"
                              >
                                [{formatTimestamp(item.timestamp_seconds!)}]
                              </button>
                            )}
                            {/* Flashcards are pre-made for every takeaway; this
                                opens the deck (manual make stays as a fallback). */}
                            {(() => {
                              const hasCard =
                                flashcardDoneIdx === idx ||
                                flashcards.some(
                                  (c) => c.source_text?.trim() === item.text.trim()
                                );
                              const cardPreparing =
                                !hasCard && isPreparing('flashcards');
                              return (
                                <button
                                  type="button"
                                  disabled={flashcardBusyIdx === idx}
                                  onClick={() => {
                                    if (hasCard || cardPreparing) {
                                      setActiveTab('flashcards');
                                    } else {
                                      void handleMakeFlashcard(item, idx);
                                    }
                                  }}
                                  title={
                                    hasCard
                                      ? 'Saved — open the Flashcards tab'
                                      : cardPreparing
                                        ? 'Flashcard is being prepared — open the Flashcards tab'
                                        : 'Make a flashcard from this takeaway'
                                  }
                                  className={`shrink-0 font-mono text-[10px] px-1.5 py-px rounded-sm border transition-colors cursor-pointer ${
                                    hasCard
                                      ? 'bg-neutral-950 text-white border-neutral-950'
                                      : 'bg-white text-neutral-500 border-neutral-300 hover:border-neutral-950 hover:text-neutral-950'
                                  } disabled:opacity-50 disabled:cursor-wait`}
                                >
                                  {flashcardBusyIdx === idx
                                    ? 'Making…'
                                    : hasCard
                                      ? '✓ Saved · View'
                                      : cardPreparing
                                        ? 'Preparing…'
                                        : 'Make flashcard'}
                                </button>
                              );
                            })()}
                          </div>
                        </div>
                        </div>
                        <DoubtButton
                          projectId={analysis.file_id}
                          text={item.text}
                          timestampSeconds={item.timestamp_seconds}
                          className="pl-6 mt-1"
                        />
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Action Items */}
            {analysis.action_items && analysis.action_items.length > 0 && (
              <div className="pt-4 border-t border-neutral-200 space-y-2.5">
                <h4 className="text-[11px] font-mono font-semibold text-neutral-950 uppercase tracking-wider">
                  Action items
                </h4>
                <div className="space-y-2">
                  {analysis.action_items.map((act, idx) => (
                    <div
                      key={idx}
                      className="p-3 rounded-sm bg-neutral-50 border border-neutral-200 text-xs space-y-1"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-neutral-950">{act.task}</span>
                        {act.timestamp && (
                          <button
                            type="button"
                            onClick={() => handleSeek(parseTimestamp(act.timestamp!))}
                            className="font-mono text-[10px] text-neutral-700 hover:underline"
                          >
                            [{act.timestamp}]
                          </button>
                        )}
                      </div>
                      <p className="text-[11px] text-neutral-500">{act.context}</p>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* --- Focused views (in-app overlays, never new browser tabs) --- */}

      {/* Chapter Detail slide-over */}
      {selectedChapterIdx !== null && (
        <ChapterDetailModal
          chapter={analysis.chapters[selectedChapterIdx]}
          index={selectedChapterIdx}
          totalChapters={analysis.chapters.length}
          transcript={analysis.transcript.filter((t) => {
            const ch = analysis.chapters[selectedChapterIdx];
            return t.start_time >= ch.start_time && t.start_time < ch.end_time;
          })}
          chapterQuestions={
            chapterQuiz
              ? chapterQuiz.questions.filter((q) => {
                  const ch = analysis.chapters[selectedChapterIdx];
                  return q.timestamp.seconds >= ch.start_time && q.timestamp.seconds < ch.end_time;
                })
              : []
          }
          quizLoading={chapterQuizLoading}
          hasQuiz={chapterQuiz !== null}
          projectId={analysis.file_id}
          onSeek={handleSeek}
          onClose={() => setSelectedChapterIdx(null)}
          onGoToQuiz={() => {
            setSelectedChapterIdx(null);
            setActiveTab('quiz');
          }}
        />
      )}

      {/* Takeaway context panel */}
      {takeawayCtx && (() => {
        const item = takeawayCtx.takeaway;
        const chapterIdx =
          typeof item.timestamp_seconds === 'number'
            ? chapterIndexForSeconds(item.timestamp_seconds)
            : -1;
        const chapter: TakeawayChapterRef | null =
          chapterIdx >= 0
            ? {
                title: analysis.chapters[chapterIdx].title,
                index: chapterIdx,
                start_time: analysis.chapters[chapterIdx].start_time,
                start_time_formatted:
                  analysis.chapters[chapterIdx].start_time_formatted ||
                  formatTimestamp(analysis.chapters[chapterIdx].start_time),
              }
            : null;
        return (
          <TakeawayContextModal
            takeaway={item}
            chapter={chapter}
            onSeek={handleSeek}
            onClose={() => setTakeawayCtx(null)}
            onOpenChapter={(idx) => {
              setTakeawayCtx(null);
              openChapter(idx);
            }}
          />
        );
      })()}

      {/* Full-screen 3D Map overlay */}
      {isMapFullscreen && (
        <div className="fixed inset-0 z-50 bg-white flex flex-col" role="dialog" aria-modal="true" aria-label="3D knowledge map, full-screen">
          <div className="flex items-center justify-between gap-3 px-4 sm:px-6 py-3 border-b border-neutral-300">
            <div className="flex items-center gap-2 min-w-0">
              <span className="w-1.5 h-1.5 rounded-full bg-neutral-950 shrink-0" />
              <span className="text-xs font-mono font-semibold tracking-wider uppercase text-neutral-950 truncate">
                Concept topology graph — full-screen
              </span>
              <span className="text-[10px] font-mono text-neutral-500 hidden sm:inline">
                {graphData.nodes.length} nodes · {graphData.links.length} links
              </span>
            </div>
            <button
              type="button"
              onClick={() => setIsMapFullscreen(false)}
              aria-label="Exit full-screen"
              className="shrink-0 flex items-center gap-1.5 px-3 py-1.5 rounded-sm bg-neutral-950 hover:bg-neutral-800 text-white text-xs font-mono font-medium transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
              <span>Exit (Esc)</span>
            </button>
          </div>
          <div className="flex-1 p-4 sm:p-6 min-h-0">
            <KnowledgeMap3D
              nodes={graphData.nodes}
              links={graphData.links}
              onSelectNode={handleMapNodeSelect}
              activeNodeId={activeMapNodeId}
              className="w-full h-full"
            />
          </div>
          <p className="px-4 sm:px-6 pb-3 text-[11px] font-mono text-neutral-500">
            Click a chapter node to open its detail view · click any other node to jump to its moment
          </p>
        </div>
      )}
    </div>
  );
};
export default WorkspacePage;
