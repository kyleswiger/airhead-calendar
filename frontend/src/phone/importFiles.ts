import { useCallback, useRef, useState } from "react";

import type { ImportConfig } from "../types";
import { megabytes } from "./importFormat";

/**
 * Files picked for an import, made ready to send as soon as they are picked,
 * so anything that cannot be sent is refused before the person presses Send.
 *
 * Photos are redrawn at a size the reader needs and no larger. That also drops
 * what the camera wrote into the file (where and when it was taken).
 */

const LONGEST_EDGE = 1568;
const JPEG_QUALITY = 0.85;
/** The contract's cap on a file name. */
const MAX_NAME = 200;
export const IMPORT_NOTE_MAX = 1000;

/** What the file picker offers. Photos of any kind: they are all sent as JPEG. */
export const IMPORT_PICKER_ACCEPT = "image/*,application/pdf,.pdf";

/** Refused, with a sentence for the person. */
class Refused extends Error {}

function isPdf(file: File): boolean {
  return file.type === "application/pdf" || (file.type === "" && /\.pdf$/i.test(file.name));
}

function shortName(name: string, extension: string): string {
  const stem = name.replace(/\.[^.]*$/, "") || "file";
  return `${stem.slice(0, MAX_NAME - extension.length)}${extension}`;
}

function toJpeg(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", JPEG_QUALITY));
}

/** Null when the browser cannot open the file as a picture. */
async function redraw(file: File): Promise<Blob | null> {
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    // Browsers turn the picture upright from its EXIF tag, for drawing as well.
    await image.decode();
    const { naturalWidth, naturalHeight } = image;
    const scale = Math.min(1, LONGEST_EDGE / Math.max(naturalWidth, naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(naturalWidth * scale);
    canvas.height = Math.round(naturalHeight * scale);
    const context = canvas.getContext("2d");
    if (context === null || canvas.width === 0 || canvas.height === 0) return null;
    // JPEG has no transparency: without this a see-through screenshot turns black.
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return await toJpeg(canvas);
  } catch {
    return null;
  } finally {
    URL.revokeObjectURL(url);
  }
}

async function shrink(file: File, maxBytes: number): Promise<File> {
  const blob = await redraw(file);
  if (blob === null) throw new Refused(`“${file.name}” couldn’t be opened as a picture.`);
  if (blob.size > maxBytes) throw new Refused(`“${file.name}” is too big, even after shrinking it.`);
  return new File([blob], shortName(file.name, ".jpg"), { type: "image/jpeg" });
}

async function prepare(file: File, config: ImportConfig): Promise<File> {
  if (isPdf(file)) {
    if (file.size === 0) throw new Refused(`“${file.name}” is empty.`);
    if (file.size > config.maxPdfBytes) {
      throw new Refused(
        `“${file.name}” is too big. PDFs can be up to ${megabytes(config.maxPdfBytes)}: try just the pages you need.`,
      );
    }
    return new File([file], shortName(file.name, ".pdf"), { type: "application/pdf" });
  }
  if (file.type.startsWith("image/")) return shrink(file, config.maxImageBytes);
  throw new Refused(`“${file.name}” isn’t a photo or a PDF.`);
}

export interface Attachment {
  id: number;
  /** As the person knows it, which is not always the name it is sent under. */
  name: string;
  /** Null while it is being made ready. */
  file: File | null;
}

export interface ImportFiles {
  attachments: readonly Attachment[];
  /** One sentence per file that was refused by the last pick. */
  problems: readonly string[];
  /** Every attachment can go. False while there are none. */
  ready: boolean;
  add: (picked: readonly File[]) => void;
  remove: (id: number) => void;
  clear: () => void;
}

export function useImportFiles(config: ImportConfig | null): ImportFiles {
  const [attachments, setAttachments] = useState<readonly Attachment[]>([]);
  const [problems, setProblems] = useState<readonly string[]>([]);
  const seq = useRef(0);

  const count = attachments.length;
  const add = useCallback(
    (picked: readonly File[]) => {
      if (config === null) return;
      const room = Math.max(0, config.maxFiles - count);
      const taken = picked.slice(0, room).map((source) => {
        seq.current += 1;
        return { id: seq.current, source };
      });
      setProblems(
        picked.length > room
          ? [`You can send up to ${config.maxFiles} files at a time, so ${picked.length - room} ${picked.length - room === 1 ? "was" : "were"} left out.`]
          : [],
      );
      setAttachments((prev) => [...prev, ...taken.map(({ id, source }) => ({ id, name: source.name, file: null }))]);
      const run = async () => {
        // One at a time: decoding several camera photos at once can exhaust a phone's memory.
        for (const { id, source } of taken) {
          try {
            const file = await prepare(source, config);
            setAttachments((prev) => prev.map((a) => (a.id === id ? { ...a, file } : a)));
          } catch (err) {
            const reason = err instanceof Refused ? err.message : `“${source.name}” couldn’t be read.`;
            setAttachments((prev) => prev.filter((a) => a.id !== id));
            setProblems((prev) => [...prev, reason]);
          }
        }
      };
      void run();
    },
    [config, count],
  );

  const remove = useCallback((id: number) => {
    setAttachments((prev) => prev.filter((a) => a.id !== id));
    setProblems([]);
  }, []);
  const clear = useCallback(() => {
    setAttachments([]);
    setProblems([]);
  }, []);

  return { attachments, problems, ready: count > 0 && attachments.every((a) => a.file !== null), add, remove, clear };
}
