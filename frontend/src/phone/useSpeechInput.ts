import type { SpeechInput, SpeechInputOptions } from "./contract";

/** Contract stub: reports "unsupported" until the speech task replaces it. */
export function useSpeechInput(_options: SpeechInputOptions): SpeechInput {
  return {
    supported: false,
    listening: false,
    interim: "",
    error: null,
    start: () => undefined,
    stop: () => undefined,
  };
}
