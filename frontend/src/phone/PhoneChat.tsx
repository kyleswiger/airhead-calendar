import type { PhoneChatProps } from "./contract";

/** Contract stub: the chat task replaces this with the real conversation + composer. */
export function PhoneChat({ intro }: PhoneChatProps) {
  return (
    <section className="ph-chat" aria-label="Ask the calendar">
      {intro}
      <textarea aria-label="Message the calendar" placeholder="Ask or add something…" />
    </section>
  );
}
