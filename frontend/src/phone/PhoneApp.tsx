import { useLayoutEffect } from "react";

import type { PhoneAppProps } from "./contract";
import { PhoneChat } from "./PhoneChat";
import { voiceAllowed } from "./voicePolicy";
import "./phone.css";

/** Contract stub: the shell task replaces this with the real header, tabs and agenda. */
export function PhoneApp({ realm, actorId, members, chat }: PhoneAppProps) {
  // The root font scale is what makes reused kiosk components phone-sized; it
  // exists only while this shell is mounted.
  useLayoutEffect(() => {
    document.documentElement.dataset["surface"] = "phone";
    return () => {
      delete document.documentElement.dataset["surface"];
    };
  }, []);

  return (
    <div className="phone">
      <main className="ph-main">
        <PhoneChat
          chat={chat}
          actor={members.get(actorId)}
          actorId={actorId}
          members={members}
          keyboardOpen={false}
          voice={voiceAllowed(realm)}
        />
      </main>
    </div>
  );
}
