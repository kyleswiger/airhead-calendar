import { useRef } from "react";

import type { ImportFiles } from "./importFiles";
import { IMPORT_NOTE_MAX, IMPORT_PICKER_ACCEPT } from "./importFiles";

function ClipIcon({ className }: { className: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path
        d="M20 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

interface AttachButtonProps {
  disabled: boolean;
  onPick: (files: readonly File[]) => void;
}

/** The composer's way into a calendar import: photos or PDFs of the calendar. */
export function AttachButton({ disabled, onPick }: AttachButtonProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={inputRef}
        type="file"
        hidden
        multiple
        accept={IMPORT_PICKER_ACCEPT}
        onChange={(event) => {
          const picked = Array.from(event.target.files ?? []);
          // So picking the same file again, after removing it, still counts as a change.
          event.target.value = "";
          if (picked.length > 0) onPick(picked);
        }}
      />
      <button
        type="button"
        className="ph-attach"
        aria-label="Attach photos or PDFs of a calendar"
        disabled={disabled}
        onClick={() => inputRef.current?.click()}
      >
        <ClipIcon className="ph-attach__icon" />
      </button>
    </>
  );
}

interface AttachmentTrayProps {
  files: ImportFiles;
  noteTooLong: boolean;
}

/** What is attached, above the composer, and anything that could not be. */
export function AttachmentTray({ files, noteTooLong }: AttachmentTrayProps) {
  const { attachments, problems, remove } = files;
  const attached = attachments.length > 0;
  return (
    <div className="ph-tray" data-empty={!attached && problems.length === 0 ? "true" : undefined}>
      {attached ? (
        <ul className="ph-tray__files" aria-label="Attached">
          {attachments.map(({ id, name, file }) => (
            <li key={id} className="ph-tray__file" data-busy={file === null ? "true" : undefined}>
              <span className="ph-tray__name">{name}</span>
              <button type="button" className="ph-tray__remove" aria-label={`Remove ${name}`} onClick={() => remove(id)}>
                <span aria-hidden="true">✕</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {/* Always mounted, so a refusal is announced. */}
      <div role="status">
        {problems.map((problem) => (
          <p key={problem} className="ph-tray__problem">
            {problem}
          </p>
        ))}
        {noteTooLong ? (
          <p className="ph-tray__problem">
            A note sent with files can be up to {IMPORT_NOTE_MAX.toLocaleString()} characters. Shorten it to send.
          </p>
        ) : null}
        {attached && problems.length === 0 && !noteTooLong ? (
          <p className="ph-tray__hint">Say who it’s for and what to include, like their grade or activities.</p>
        ) : null}
      </div>
    </div>
  );
}

/** The files in the person's own message. */
export function SentFiles({ names }: { names: readonly string[] }) {
  return (
    <ul className="ph-sent" aria-label="Attached">
      {names.map((name, index) => (
        <li key={index} className="ph-sent__file">
          <ClipIcon className="ph-sent__icon" />
          <span className="ph-sent__name">{name}</span>
        </li>
      ))}
    </ul>
  );
}
