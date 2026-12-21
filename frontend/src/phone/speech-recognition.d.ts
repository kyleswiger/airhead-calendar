/*
 * The slice of the Web Speech API recogniser that `useSpeechInput` uses.
 *
 * TypeScript's lib.dom ships `SpeechRecognitionResult(List)` and
 * `SpeechRecognitionAlternative` but not the recogniser, its events, or the
 * `webkit` prefix. The names here are deliberately not `SpeechRecognition*`
 * so a future lib.dom that adds them cannot collide with this file.
 */

type SpeechRecognizerErrorCode =
  | "aborted"
  | "audio-capture"
  | "language-not-supported"
  | "network"
  | "no-speech"
  | "not-allowed"
  | "service-not-allowed";

interface SpeechRecognizerResultEvent extends Event {
  readonly resultIndex: number;
  readonly results: SpeechRecognitionResultList;
}

interface SpeechRecognizerErrorEvent extends Event {
  /** A `SpeechRecognizerErrorCode`; typed as string because engines have shipped others. */
  readonly error: string;
  readonly message: string;
}

interface SpeechRecognizer extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  lang: string;
  onstart: ((event: Event) => void) | null;
  onaudiostart: ((event: Event) => void) | null;
  onresult: ((event: SpeechRecognizerResultEvent) => void) | null;
  onnomatch: ((event: SpeechRecognizerResultEvent) => void) | null;
  onerror: ((event: SpeechRecognizerErrorEvent) => void) | null;
  onend: ((event: Event) => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

type SpeechRecognizerConstructor = new () => SpeechRecognizer;

interface Window {
  SpeechRecognition?: SpeechRecognizerConstructor;
  webkitSpeechRecognition?: SpeechRecognizerConstructor;
}
