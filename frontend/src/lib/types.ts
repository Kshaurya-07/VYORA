export interface Chapter {
  start_time: number;
  start_time_formatted: string;
  end_time: number;
  end_time_formatted: string;
  title: string;
  summary: string;
  key_moments: string[];
}

export interface TranscriptSegment {
  start_time: number;
  start_time_formatted: string;
  end_time: number;
  end_time_formatted: string;
  speaker: string;
  text: string;
}

export interface VisualScene {
  start_time: number;
  start_time_formatted: string;
  end_time: number;
  end_time_formatted: string;
  description: string;
  visual_elements: string[];
  detected_text: string[];
}

export interface EntityItem {
  name: string;
  category: string;
  description: string;
  mentions_count: number;
  timestamps: string[];
}

export interface ActionItem {
  task: string;
  assignee_or_speaker?: string;
  context: string;
  timestamp?: string;
}

export interface SentimentAndTone {
  overall?: string;
  energy_level?: string;
  communication_style?: string;
}

export interface KeyTakeaway {
  text: string;
  timestamp_seconds?: number;
  priority?: 'must-remember' | 'good-to-know';
}

export interface ExamNoteDefinition {
  term: string;
  definition: string;
}

export interface ExamNoteConcept {
  title: string;
  explanation: string;
  needs_visual?: boolean;
  image_data_uri?: string;
}

export interface ExamNoteQuestion {
  question: string;
  answer: string;
}

export interface ExamQuestion {
  question: string;
  answer: string;
  marks: 2 | 5 | 10;
  chapter: string;
  timestamp_seconds?: number | null;
}

export interface DoubtResponse {
  explanation: string;
  language?: string;
}

export interface ExamNote {
  definitions: ExamNoteDefinition[];
  concepts: ExamNoteConcept[];
  formulas: string[];
  must_remember: string[];
  likely_questions: ExamNoteQuestion[];
}

export interface MindMapNode {
  label: string;
  timestamp_seconds?: number | null;
  children: MindMapNode[];
}

export interface MindMap {
  root: string;
  children: MindMapNode[];
}

/** Typed relation between two concepts (direction fixed by type). */
export type ConceptRelationType =
  | 'parent_of' // source is the broader parent topic of target
  | 'prerequisite_of' // source must be understood before target
  | 'part_of' // source is a component/part of target
  | 'leads_to' // source leads to / causes / results in target
  | 'example_of' // source is an example of target
  | 'related_to';

export interface ConceptNode {
  id: string;
  label: string;
  explanation: string;
  /** 3 = core concept, 2 = important, 1 = supporting detail. */
  importance: number;
  chapter?: string;
  timestamp_seconds?: number | null;
}

export interface ConceptRelation {
  source: string;
  target: string;
  type: ConceptRelationType;
  label?: string;
}

/** Interactive concept graph (step 4, EDT-013), stored per project. */
export interface ConceptGraph {
  title: string;
  concepts: ConceptNode[];
  relations: ConceptRelation[];
}

/** Auto-preparation state: every feature is pre-generated after processing. */
export type PreparedFeature =
  | 'quiz'
  | 'flashcards'
  | 'exam_note'
  | 'exam_questions'
  | 'mindmap'
  | 'concept_graph';

export interface PreparationStatus {
  project_id: string;
  language: string;
  features: Record<
    PreparedFeature,
    { status: 'ready' | 'preparing' | 'failed'; attempts: number; error?: string | null }
  >;
  ready_count: number;
  total: number;
  all_ready: boolean;
  any_failed: boolean;
}

export interface MediaAnalysisResult {
  file_id: string;
  filename: string;
  media_type: 'video' | 'audio';
  duration_seconds: number;
  duration_formatted: string;
  title: string;
  overview: string;
  executive_summary: string;
  key_takeaways: (string | KeyTakeaway)[];
  tldr_one_line?: string;
  tldr_short?: string;
  summary_localized?: string;
  key_takeaways_localized?: string[];
  summary_language?: string;
  exam_note?: ExamNote;
  exam_note_language?: string;
  exam_questions?: ExamQuestion[];
  exam_questions_language?: string;
  mindmap?: MindMap;
  mindmap_language?: string;
  concept_graph?: ConceptGraph;
  concept_graph_language?: string;
  preparation?: PreparationStatus;
  simple_summary?: string;
  chapters: Chapter[];
  transcript: TranscriptSegment[];
  visual_scenes: VisualScene[];
  entities: EntityItem[];
  action_items: ActionItem[];
  sentiment_and_tone: SentimentAndTone;
  created_at: string;
  selected_model?: string;
  model_selection_mode?: 'automatic' | 'preferred_override' | 'fallback';
  source_url?: string;
}

export interface ProjectSummary {
  id: string;
  title: string;
  description: string;
  media_type: 'video' | 'audio';
  filename: string;
  source_url?: string;
  duration_seconds: number;
  duration_formatted: string;
  status: 'QUEUED' | 'PROCESSING' | 'COMPLETED' | 'FAILED';
  chapter_count: number;
  transcript_count: number;
  created_at: string;
}

export interface Note {
  id: string;
  project_id: string;
  user_id: string;
  timestamp_seconds?: number;
  timestamp_formatted?: string;
  title: string;
  content: string;
  created_at: string;
}

export interface Bookmark {
  id: string;
  project_id: string;
  user_id: string;
  timestamp_seconds: number;
  timestamp_formatted: string;
  label: string;
  created_at: string;
}

export interface TimestampCitation {
  seconds: number;
  formatted: string;
  context: string;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  citations?: TimestampCitation[];
  timestamp: string;
}

export interface UserProfile {
  id: string;
  email: string;
  name: string;
}

export type ProcessingStage =
  | 'QUEUED'
  | 'UPLOADING'
  | 'VALIDATING'
  | 'EXTRACTING_MEDIA'
  | 'SENDING_TO_AI'
  | 'ANALYZING_VIDEO'
  | 'GENERATING_CHAPTERS'
  | 'SAVING_RESULTS'
  | 'EXTRACTING_AUDIO'
  | 'TRANSCRIBING'
  | 'IDENTIFYING_CHAPTERS'
  | 'INDEXING'
  | 'FINALIZING'
  | 'COMPLETED'
  | 'FAILED';

export interface ProcessingJobStatus {
  job_id: string;
  project_id?: string;
  stage: ProcessingStage;
  progress_percent: number;
  message: string;
  error_message?: string;
  selected_model?: string;
  model_selection_mode?: string;
  fallback_history?: string;
}

export interface QuizQuestion {
  question: string;
  options: string[];
  correct_answer_index: number;
  explanation: string;
  timestamp: TimestampCitation;
}

export interface Quiz {
  project_id: string;
  questions: QuizQuestion[];
  question_count: number;
  model?: string;
  created_at: string;
}

export interface Flashcard {
  id: string;
  front: string;
  back: string;
  source_timestamp_seconds?: number;
  source_text: string;
  created_at: string;
}
