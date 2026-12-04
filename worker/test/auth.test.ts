import { describe, expect, it } from "vitest";
import { derivedSecret, secretsMatch } from "../src/auth";

describe("derived secrets", () => {
  it("match the Python side (tests/test_telegram.py)", async () => {
    expect(await derivedSecret("123:abc", "ranker-ingest")).toBe(
      "ea73d2f852971a969e3aaaf55c4aa0655f195849e5db0f49b89f40a4ca457849",
    );
    expect(await derivedSecret("123:abc", "telegram-webhook")).toBe(
      "1c778037f1e30a10c6c5c5f54e278ecdbc1ba1e26539780f3b003ccffe4b23b3",
    );
  });
  it("compare safely", () => {
    expect(secretsMatch("abc", "abc")).toBe(true);
    expect(secretsMatch("abd", "abc")).toBe(false);
    expect(secretsMatch(null, "abc")).toBe(false);
    expect(secretsMatch("ab", "abc")).toBe(false);
  });
});
