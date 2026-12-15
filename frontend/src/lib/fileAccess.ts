/**
 * Open/save local text files. Uses the File System Access API where the browser has it
 * (Chrome/Edge: save writes back to the same file); otherwise falls back to a file input
 * and a download.
 */

// Minimal typings: the File System Access API is not in TypeScript's DOM lib
interface WritableStream {
  write(data: string): Promise<void>;
  close(): Promise<void>;
}
export interface FileHandle {
  name: string;
  getFile(): Promise<File>;
  createWritable(): Promise<WritableStream>;
}
interface PickerType {
  description: string;
  accept: Record<string, string[]>;
}
interface FsWindow {
  showOpenFilePicker?(o: { types: PickerType[]; multiple?: boolean }): Promise<FileHandle[]>;
  showSaveFilePicker?(o: { types: PickerType[]; suggestedName?: string }): Promise<FileHandle>;
}

export const TEXT_EXTENSIONS = [".md", ".markdown", ".tex", ".txt"];
const TYPES: PickerType[] = [
  { description: "文章（Markdown / LaTeX / テキスト）", accept: { "text/plain": TEXT_EXTENSIONS } },
];

export interface OpenedFile {
  name: string;
  text: string;
  handle: FileHandle | null;
}

const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";

/** Ask the user for a file. null when cancelled. */
export async function openTextFile(): Promise<OpenedFile | null> {
  const w = window as unknown as FsWindow;
  if (w.showOpenFilePicker) {
    try {
      const [handle] = await w.showOpenFilePicker({ types: TYPES });
      const file = await handle.getFile();
      return { name: file.name, text: await file.text(), handle };
    } catch (e) {
      if (isAbort(e)) return null;
      throw e;
    }
  }
  const file = await pickWithInput();
  return file ? { name: file.name, text: await file.text(), handle: null } : null;
}

function pickWithInput(): Promise<File | null> {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = TEXT_EXTENSIONS.join(",");
    input.addEventListener("change", () => resolve(input.files?.[0] ?? null));
    input.addEventListener("cancel", () => resolve(null));
    input.click();
  });
}

/**
 * Save `text`. With a handle, writes to that file; with `saveAs` or no handle, asks where.
 * Returns the file it was written to (handle null for a plain download), or null when cancelled.
 */
export async function saveTextFile(
  text: string,
  current: { name: string | null; handle: FileHandle | null },
  saveAs = false,
): Promise<{ name: string; handle: FileHandle | null } | null> {
  const w = window as unknown as FsWindow;
  let handle = saveAs ? null : current.handle;
  if (!handle && w.showSaveFilePicker) {
    try {
      handle = await w.showSaveFilePicker({ types: TYPES, suggestedName: current.name ?? "untitled.md" });
    } catch (e) {
      if (isAbort(e)) return null;
      throw e;
    }
  }
  if (handle) {
    const out = await handle.createWritable();
    await out.write(text);
    await out.close();
    return { name: handle.name, handle };
  }
  // No File System Access API: download a copy
  const name = current.name ?? "untitled.md";
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return { name, handle: null };
}
