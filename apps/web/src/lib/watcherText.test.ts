import { describe, expect, it } from "vitest";
import { clipText, headlineLine, isTopicWatcher, safeHeadlineUrl, watcherTopic, type TopicWatcherLike } from "./watcherText";

const news = (extra: Partial<TopicWatcherLike> = {}): TopicWatcherLike => ({
  trigger: { event: "news.topic", topic: "Tesla", match: { topic: "Tesla" } },
  ...extra,
});

describe("watcherText", () => {
  it("recognises news-topic watchers only", () => {
    expect(isTopicWatcher(news())).toBe(true);
    expect(isTopicWatcher({ trigger: { event: "ticket.created", match: {} } })).toBe(false);
    expect(isTopicWatcher(null)).toBe(false);
  });

  it("reads the topic from the row, the trigger or the match", () => {
    expect(watcherTopic(news({ topic: "  Apple  " }))).toBe("Apple");
    expect(watcherTopic(news())).toBe("Tesla");
    expect(watcherTopic({ trigger: { event: "news.topic", match: { topic: "Isro" } } })).toBe("Isro");
    expect(watcherTopic({ trigger: { event: "news.topic", match: null } })).toBe("");
  });

  it("clips long text on a word boundary", () => {
    expect(clipText("short", 10)).toBe("short");
    const out = clipText("Tesla recalls twelve thousand Model Y units over a seat belt fault", 30);
    expect(out.length).toBeLessThanOrEqual(30);
    expect(out.endsWith("…")).toBe(true);
    expect(out).not.toMatch(/\s…$/);
  });

  it("formats the last-seen headline with its source", () => {
    expect(headlineLine(news({ lastHeadline: { title: "Tesla opens a plant", source: "Wire" } }))).toBe(
      "“Tesla opens a plant” · Wire",
    );
    expect(headlineLine(news({ lastHeadline: { title: "No source here" } }))).toBe("“No source here”");
    expect(headlineLine(news())).toBe("Waiting for the first check");
    expect(headlineLine(news({ lastHeadline: { title: "", checkedAt: "2026-01-01T00:00:00Z" } }))).toBe("No headlines yet");
  });

  it("only exposes http(s) headline links", () => {
    expect(safeHeadlineUrl(news({ lastHeadline: { title: "x", url: "https://news.example/a" } }))).toBe(
      "https://news.example/a",
    );
    expect(safeHeadlineUrl(news({ lastHeadline: { title: "x", url: "javascript:alert(1)" } }))).toBeNull();
    expect(safeHeadlineUrl(news({ lastHeadline: { title: "x", url: "not a url" } }))).toBeNull();
    expect(safeHeadlineUrl(news())).toBeNull();
  });
});
