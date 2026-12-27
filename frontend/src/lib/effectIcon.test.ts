import { describe, expect, it } from "vitest";

import { effectIconUrl } from "@/lib/effectIcon";

describe("effectIconUrl", () => {
  it("resolves BWIKI icons for abnormal effects and marks", () => {
    expect(effectIconUrl("effect_poison", "中毒效果")).toBe("/icons/game-descriptions/中毒.png");
    expect(effectIconUrl("effect_burn", "灼烧效果")).toBe("/icons/game-descriptions/灼烧.png");
    expect(effectIconUrl("effect_poison_mark", "中毒印记")).toBe(
      "/icons/game-descriptions/中毒印记.png",
    );
    expect(effectIconUrl("effect_starfall_mark", "星陨印记")).toBe(
      "/icons/game-descriptions/星陨印记.png",
    );
  });
});
