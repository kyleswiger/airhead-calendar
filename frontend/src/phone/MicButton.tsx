import type { SpeechInput } from "./contract";

interface MicButtonProps {
  speech: SpeechInput;
  /** e.g. a confirmation gate is open, or a turn is in flight. */
  disabled?: boolean;
}

/** Contract stub. The push-to-talk button for the composer; renders nothing when unsupported. */
export function MicButton(_props: MicButtonProps) {
  return null;
}

interface MicStatusProps {
  speech: SpeechInput;
}

/**
 * Contract stub. The always-visible "mic is open" indicator (PRD §12) plus the
 * live interim transcript and any speech error; renders nothing when idle.
 */
export function MicStatus(_props: MicStatusProps) {
  return null;
}
