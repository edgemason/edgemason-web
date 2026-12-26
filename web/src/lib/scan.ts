import type { ScanState } from "./types";

/** True while the computer isn't working on an unfinished test, so none of its steps is running. */
export function isComputerIdle(scan: ScanState | null): boolean {
  return scan?.state === "not_started" || scan?.state === "silent" || scan?.state === "link_expired";
}
