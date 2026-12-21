import type { SpeechInput } from "./contract";
import "./phone-speech.css";

interface MicButtonProps {
  speech: SpeechInput;
  /** e.g. a confirmation gate is open, or a turn is in flight. */
  disabled?: boolean;
}

/**
 * The push-to-talk button for the composer; renders nothing when unsupported.
 *
 * A toggle, not press-and-hold: the first-use permission prompt interrupts a
 * hold, and a long press on iOS opens the selection callout. `disabled` stops
 * the mic from being opened but never from being closed.
 */
export function MicButton({ speech, disabled = false }: MicButtonProps) {
  if (!speech.supported) return null;
  const { listening } = speech;
  return (
    <button
      type="button"
      className="ph-mic"
      data-listening={listening ? "true" : undefined}
      aria-pressed={listening}
      aria-label={listening ? "Stop voice input" : "Start voice input"}
      disabled={disabled && !listening}
      onClick={listening ? speech.stop : speech.start}
    >
      {listening ? <StopIcon /> : <MicIcon />}
    </button>
  );
}

function MicIcon() {
  return (
    <svg className="ph-mic__icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor" />
      <path
        d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
      />
    </svg>
  );
}

function StopIcon() {
  return (
    <svg className="ph-mic__icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" />
    </svg>
  );
}

interface MicStatusProps {
  speech: SpeechInput;
}

/**
 * The always-visible "mic is open" indicator (PRD §12) plus the live interim
 * transcript and any speech error; renders nothing when idle.
 */
export function MicStatus({ speech }: MicStatusProps) {
  if (speech.listening) {
    return (
      <div className="ph-mic-status ph-mic-status--live" role="status">
        <p className="ph-mic-status__head">
          <span className="ph-mic-status__dot" aria-hidden="true" />
          Listening… tap the mic to stop
        </p>
        {speech.interim && (
          // Not announced word by word: the final text lands in the composer.
          <p className="ph-mic-status__interim" aria-live="off">
            {speech.interim}
          </p>
        )}
        <p className="ph-mic-status__note">
          Your browser's speech service turns this into text. Airhead never stores audio.
        </p>
      </div>
    );
  }
  if (speech.error) {
    return (
      <div className="ph-mic-status ph-mic-status--error" role="status">
        <p>{speech.error}</p>
      </div>
    );
  }
  return null;
}
