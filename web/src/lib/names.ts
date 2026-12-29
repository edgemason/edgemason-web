/** Plain-language names for the backend's version and skip-reason codes. */

const RECIPES: Record<string, string> = {
  fp32: "Original (FP32)",
  int8_full: "INT8, all layers",
  int8_k1: "INT8, 1 layer kept FP32",
  int8_k2: "INT8, 2 layers kept FP32",
  int8_k4: "INT8, 4 layers kept FP32",
};

export function recipeName(recipe: string): string {
  return RECIPES[recipe] ?? recipe;
}

// "4 times" is MAX_CANDIDATE_RETRIES + 1 on the server; a server test compares them.
export function skipText(reason: string | null): string {
  if (!reason) return "skipped";
  if (reason === "exceeds_device_ram") return "too big for this Pi's memory";
  if (reason === "no_quantizable_ops") return "no layer can be made INT8";
  if (reason === "device_stopped_responding") return "your Pi stopped responding 4 times";
  if (reason.startsWith("op_not_quantizable")) {
    return `cannot be made INT8 (${reason.split(":")[1]?.trim() ?? "unsupported layer"})`;
  }
  return reason;
}
