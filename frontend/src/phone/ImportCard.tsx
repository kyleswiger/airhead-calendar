import { useEffect, type ReactNode } from "react";

import { events, jobErrorText } from "./importFormat";
import { checkAgain, giveUp, isReading, resend, trackImport, type ImportItem } from "./importJobs";

interface ImportCardProps {
  item: ImportItem;
  onReview: (key: string) => void;
  onUndo: (key: string) => void;
  /** Sends the same events again after an add that ended without a clear answer. */
  onAddAgain: (key: string) => void;
  /** Not from this conversation: says where the events came from, and says it quietly. */
  earlier?: boolean;
}

interface Face {
  title: string;
  text?: string;
  tone?: "done" | "failed" | "busy";
  actions?: ReactNode;
}

function button(label: string, onClick: () => void, primary = false): ReactNode {
  return (
    <button
      key={label}
      type="button"
      className={`ph-btn ph-btn--small${primary ? " ph-import__primary" : ""}`}
      onClick={onClick}
    >
      {label}
    </button>
  );
}

/** What the card says. One state at a time, most current first: doing, then stuck, then the server's word. */
function faceOf({ item, onReview, onUndo, onAddAgain, earlier = false }: ImportCardProps): Face {
  const { key, job, activity, problem } = item;
  const failure = problem !== null ? { text: problem } : {};

  if (activity !== null) {
    switch (activity.kind) {
      case "uploading":
        return {
          title: "Sending your files",
          text:
            activity.done < activity.total
              ? `Uploading ${activity.done + 1} of ${activity.total}…`
              : "Sent. Starting to read…",
          tone: "busy",
        };
      case "adding":
        return { title: "Adding events", text: `${activity.done} of ${activity.total} so far…`, tone: "busy" };
      case "removing":
        return {
          title: "Taking events off again",
          // After an unclear add nobody knows how many there are, if any.
          text: activity.total > 0 ? `${activity.done} of ${activity.total} so far…` : "Checking your calendar…",
          tone: "busy",
        };
      case "discarding":
        return { title: "Discarding…", tone: "busy" };
    }
  }
  if (item.unsent) {
    return {
      title: "Your files weren’t sent",
      ...failure,
      tone: "failed",
      ...(item.canResend
        ? {
            actions: (
              <>
                {button("Try again", () => resend(key), true)}
                {button("Cancel", () => giveUp(key))}
              </>
            ),
          }
        : {}),
    };
  }
  if (isReading(item)) {
    if (item.stalled) {
      return problem !== null && job === null
        ? { title: "Import not available", text: problem, tone: "failed" }
        : {
            title: "Still reading",
            text: problem ?? "This is taking longer than usual.",
            actions: button("Check again", () => checkAgain(key)),
          };
    }
    return {
      title: "Reading the calendar",
      text:
        problem ??
        (item.slow
          ? "Big calendars can take several minutes. You can leave this screen; it’ll be here when you come back."
          : "This usually takes a minute or two. Nothing is added until you’ve checked it."),
      tone: "busy",
    };
  }
  if (job === null) return { title: "Import not available", ...failure, tone: "failed" };

  const { drafts, applied } = job.counts;
  const recover = (
    <>
      {item.unsure !== null ? button("Try again", () => onAddAgain(key), true) : null}
      {button("Undo", () => onUndo(key))}
      {button("Review", () => onReview(key))}
    </>
  );
  switch (job.status) {
    case "ready":
      if (item.unsure !== null) return { title: "Adding didn’t finish", ...failure, tone: "failed", actions: recover };
      return {
        title:
          item.undone === null
            ? `Found ${events(drafts)}`
            : item.undone > 0
              ? "Taken off your calendar again"
              : "Nothing left on your calendar",
        text:
          problem ??
          (item.undone !== null
            ? `The ${events(drafts)} it found are still here if you want them.`
            : "Nothing is added until you’ve checked the list."),
        actions: button("Review", () => onReview(key), true),
      };
    case "applied":
      return {
        title: `Added ${events(applied)}${earlier ? " from a calendar import" : ""}`,
        ...failure,
        ...(earlier ? {} : { tone: "done" as const }),
        actions: recover,
      };
    case "discarded":
      return {
        title: "Import discarded",
        ...(applied === 0 ? { text: "Nothing was added to your calendar." } : {}),
      };
    default:
      return { title: "Couldn’t read that calendar", text: jobErrorText(job.error), tone: "failed" };
  }
}

/** One import in the conversation, from upload to undo. It changes in place; it is never repeated. */
export function ImportCard(props: ImportCardProps) {
  const { item, earlier = false } = props;
  const { title, text, tone, actions } = faceOf(props);
  return (
    <article
      className={`ph-import${tone !== undefined ? ` ph-import--${tone}` : ""}${earlier ? " ph-import--earlier" : ""}`}
      data-import={item.key}
      tabIndex={-1}
      aria-label="Calendar import"
    >
      <p className="ph-import__title">
        {tone === "busy" ? (
          <span className="ph-chat__dots" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
        ) : null}
        {tone === "done" ? <span aria-hidden="true">✓</span> : null}
        <span>{title}</span>
      </p>
      {text !== undefined ? <p className="ph-import__text">{text}</p> : null}
      {actions !== undefined ? <div className="ph-import__actions">{actions}</div> : null}
    </article>
  );
}

interface AgentImportCardProps extends Omit<ImportCardProps, "item" | "earlier"> {
  importId: string;
  item: ImportItem | undefined;
}

/** The same card for an import the agent started: this page first hears of it here. */
export function AgentImportCard({ importId, item, ...rest }: AgentImportCardProps) {
  useEffect(() => trackImport(importId), [importId]);
  return item !== undefined ? <ImportCard item={item} {...rest} /> : null;
}

/** An import from an earlier visit is still waiting for someone to look at it. */
export function ImportBanner({ onOpen }: { onOpen: () => void }) {
  return (
    <div className="ph-import-banner" role="status">
      <p className="ph-import-banner__text">A calendar import is ready to review</p>
      <button type="button" className="ph-btn ph-btn--small" onClick={onOpen}>
        Review
      </button>
    </div>
  );
}
