import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type Ref } from "react";

import { fetchAuthConfig, type AuthConfig } from "../api";
import { AuthError, completeNewPassword, signIn, type CognitoConfig } from "../auth";

interface LaunchProps {
  /** Shown above the buttons, e.g. after a session was revoked. */
  notice?: string;
  onFamily: () => void;
  onDemo: () => void;
}

type Step =
  | { kind: "choose" }
  | { kind: "signIn" }
  | { kind: "newPassword"; username: string; session: string };

function describe(err: unknown): string {
  if (err instanceof AuthError) {
    switch (err.code) {
      case "NotAuthorizedException":
      case "UserNotFoundException":
        return "That username and password didn’t match.";
      case "InvalidPasswordException":
        return err.message;
      case "PasswordResetRequiredException":
        return "This account needs a password reset by the owner.";
      case "TooManyRequestsException":
      case "LimitExceededException":
        return "Too many attempts. Wait a minute and try again.";
      default:
        return err.message;
    }
  }
  return "Couldn’t reach the sign-in service. Check the connection and try again.";
}

function EyeIcon({ crossed }: { crossed: boolean }) {
  return (
    <svg className="launch__reveal-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <g fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z" />
        <circle cx="12" cy="12" r="3" />
        {crossed ? <path d="M4 20 20 4" /> : null}
      </g>
    </svg>
  );
}

interface PasswordFieldProps {
  label: string;
  autoComplete: "current-password" | "new-password";
  value: string;
  onChange: (value: string) => void;
  /** The characters are readable. `Launch` owns this, so it can hide them on submit. */
  revealed: boolean;
  onReveal: (revealed: boolean) => void;
  minLength?: number;
  inputRef?: Ref<HTMLInputElement>;
}

function PasswordField({
  label,
  autoComplete,
  value,
  onChange,
  revealed,
  onReveal,
  minLength,
  inputRef,
}: PasswordFieldProps) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const caret = useRef<[number, number] | null>(null);

  // Changing an input's type sends its caret to the start; put it back where it was.
  const field = () => root.current?.querySelector("input") ?? null;
  const toggle = () => {
    const input = field();
    if (input !== null && input === document.activeElement) {
      caret.current = [input.selectionStart ?? value.length, input.selectionEnd ?? value.length];
    }
    onReveal(!revealed);
  };
  useLayoutEffect(() => {
    const input = field();
    if (input === null || caret.current === null) return;
    // Chromium resets the caret at the next layout after a type change, so have that layout now.
    void input.offsetWidth;
    input.setSelectionRange(...caret.current);
    caret.current = null;
  }, [revealed]);

  return (
    <div className="launch__label">
      {/* Not wrapped around the field: the button's name would become part of the field's. */}
      <label htmlFor={id}>{label}</label>
      <div className="launch__secret" ref={root}>
        <input
          id={id}
          ref={inputRef}
          className="launch__input"
          type={revealed ? "text" : "password"}
          autoComplete={autoComplete}
          // Only matter while revealed: a plain text field would be capitalised and spell-checked.
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          minLength={minLength}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          required
        />
        <button
          type="button"
          className="launch__reveal"
          aria-pressed={revealed}
          aria-label={revealed ? "Hide password" : "Show password"}
          // Focus stays in the field, so the on-screen keyboard stays up.
          onMouseDown={(e) => e.preventDefault()}
          onClick={toggle}
        >
          <EyeIcon crossed={revealed} />
        </button>
      </div>
    </div>
  );
}

/**
 * First screen on a fresh device: the private family calendar (Cognito
 * sign-in) or the public demo. Once signed in, the kitchen screen skips this
 * on every reload until someone signs out or the session is revoked.
 */
export function Launch({ notice, onFamily, onDemo }: LaunchProps) {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [configError, setConfigError] = useState(false);
  const [step, setStep] = useState<Step>({ kind: "choose" });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [revealed, setRevealed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const firstField = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    fetchAuthConfig(controller.signal)
      .then(setConfig)
      .catch(() => {
        if (!controller.signal.aborted) setConfigError(true);
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (step.kind !== "choose") firstField.current?.focus();
  }, [step.kind]);

  const cognito: CognitoConfig | null =
    config?.familyLogin && config.region !== null && config.clientId !== null
      ? { region: config.region, clientId: config.clientId }
      : null;

  /** Every step starts with its password hidden. */
  const goTo = (next: Step) => {
    setRevealed(false);
    setStep(next);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (cognito === null || busy) return;
    setBusy(true);
    setRevealed(false);
    setError(null);
    try {
      if (step.kind === "newPassword") {
        await completeNewPassword(cognito, step.username, step.session, newPassword);
        onFamily();
        return;
      }
      const result = await signIn(cognito, username.trim(), password);
      if (result.kind === "newPasswordRequired") {
        setPassword("");
        goTo({ kind: "newPassword", username: result.username, session: result.session });
      } else {
        onFamily();
      }
    } catch (err) {
      setError(describe(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="launch">
      <div className="launch__card">
        <h1 className="launch__title">Airhead</h1>
        <p className="launch__subtitle">Family calendar</p>
        {notice !== undefined ? (
          <p className="launch__notice" role="status">
            {notice}
          </p>
        ) : null}

        {step.kind === "choose" ? (
          <div className="launch__choices">
            <button
              type="button"
              className="launch__btn launch__btn--primary"
              disabled={cognito === null}
              onClick={() => goTo({ kind: "signIn" })}
            >
              Sign in to our calendar
            </button>
            {config !== null && cognito === null ? (
              <p className="launch__hint">Family sign-in isn’t set up on this server yet.</p>
            ) : null}
            {configError ? <p className="launch__hint">Can’t reach the server right now.</p> : null}
            <button type="button" className="launch__btn" onClick={onDemo}>
              View the demo
            </button>
          </div>
        ) : (
          <form className="launch__form" onSubmit={(e) => void submit(e)}>
            {step.kind === "signIn" ? (
              <>
                <label className="launch__label">
                  Username
                  <input
                    ref={firstField}
                    className="launch__input"
                    autoComplete="username"
                    autoCapitalize="none"
                    spellCheck={false}
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    required
                  />
                </label>
                <PasswordField
                  label="Password"
                  autoComplete="current-password"
                  value={password}
                  onChange={setPassword}
                  revealed={revealed}
                  onReveal={setRevealed}
                />
              </>
            ) : (
              <PasswordField
                label="Choose a new password (12+ characters, with a number)"
                autoComplete="new-password"
                minLength={12}
                value={newPassword}
                onChange={setNewPassword}
                revealed={revealed}
                onReveal={setRevealed}
                inputRef={firstField}
              />
            )}
            {error !== null ? (
              <p className="launch__error" role="alert">
                {error}
              </p>
            ) : null}
            <div className="launch__actions">
              <button type="submit" className="launch__btn launch__btn--primary" disabled={busy}>
                {busy ? "Signing in…" : step.kind === "newPassword" ? "Set password" : "Sign in"}
              </button>
              <button
                type="button"
                className="launch__btn"
                disabled={busy}
                onClick={() => {
                  setError(null);
                  goTo({ kind: "choose" });
                }}
              >
                Back
              </button>
            </div>
          </form>
        )}
      </div>
    </main>
  );
}
