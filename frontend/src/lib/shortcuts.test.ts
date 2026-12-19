import { describe, expect, it } from "vitest";
import { matchShortcut } from "./shortcuts";

const ev = (patch: Partial<KeyboardEvent>) => ({
  key: "",
  code: "",
  metaKey: false,
  ctrlKey: false,
  altKey: false,
  shiftKey: false,
  ...patch,
});

describe("matchShortcut", () => {
  it("matches file, edit, and help shortcuts with Cmd/Ctrl", () => {
    expect(matchShortcut(ev({ metaKey: true, key: "s" }))).toBe("save");
    expect(matchShortcut(ev({ metaKey: true, shiftKey: true, key: "S" }))).toBe("saveAs");
    expect(matchShortcut(ev({ ctrlKey: true, key: "o" }))).toBe("open");
    expect(matchShortcut(ev({ metaKey: true, shiftKey: true, key: "r" }))).toBe("recheckAll");
    expect(matchShortcut(ev({ metaKey: true, shiftKey: true, key: "k" }))).toBe("approveCursor");
    expect(matchShortcut(ev({ metaKey: true, shiftKey: true, key: "x" }))).toBe("toggleExclude");
    expect(matchShortcut(ev({ metaKey: true, key: "/", code: "Slash" }))).toBe("help");
  });

  it("matches Alt/Option navigation, cursor recheck, and tab shortcuts using e.code", () => {
    // On macOS, Option+R produces key="®" while code="KeyR"
    expect(matchShortcut(ev({ altKey: true, key: "®", code: "KeyR" }))).toBe("recheckCursor");
    expect(matchShortcut(ev({ altKey: true, shiftKey: true, key: "‰", code: "KeyR" }))).toBe("recheckAll");
    expect(matchShortcut(ev({ altKey: true, key: "ArrowDown", code: "ArrowDown" }))).toBe("nextFlagged");
    expect(matchShortcut(ev({ altKey: true, key: "ArrowUp", code: "ArrowUp" }))).toBe("prevFlagged");
    expect(matchShortcut(ev({ altKey: true, key: "¡", code: "Digit1" }))).toBe("tab1");
    expect(matchShortcut(ev({ altKey: true, key: "™", code: "Digit2" }))).toBe("tab2");
    expect(matchShortcut(ev({ altKey: true, key: "£", code: "Digit3" }))).toBe("tab3");
    expect(matchShortcut(ev({ altKey: true, key: "¢", code: "Digit4" }))).toBe("tab4");
  });

  it("ignores plain typing", () => {
    expect(matchShortcut(ev({ key: "s", code: "KeyS" }))).toBeNull();
    expect(matchShortcut(ev({ key: "r", code: "KeyR" }))).toBeNull();
  });
});
