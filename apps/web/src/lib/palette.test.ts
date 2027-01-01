import { describe, expect, it } from "vitest";
import { filterCommands, scoreCommand } from "./palette";

const cmds = [
  { title: "Go to Ambient", group: "Navigate", keywords: ["core", "home"] },
  { title: "Go to Command Deck", group: "Navigate", keywords: ["tasks"] },
  { title: "Start the morning brief", group: "Ask AYRA", keywords: ["brief"] },
  { title: "Switch to light theme", group: "Preferences", keywords: ["appearance", "dark"] },
  { title: "Mute microphone", group: "Preferences", keywords: ["mic"] },
  { title: "Simulate ticket.created (dev)", group: "Developer", keywords: ["dev"] },
];

describe("command palette filtering", () => {
  it("returns everything in authored order for an empty query", () => {
    expect(filterCommands(cmds, "   ").map((c) => c.title)).toEqual(cmds.map((c) => c.title));
  });
  it("ranks title prefix and word-start matches first", () => {
    expect(filterCommands(cmds, "mute")[0]!.title).toBe("Mute microphone");
    expect(filterCommands(cmds, "deck")[0]!.title).toBe("Go to Command Deck");
  });
  it("matches keywords and groups", () => {
    expect(filterCommands(cmds, "appearance").map((c) => c.title)).toEqual(["Switch to light theme"]);
    expect(filterCommands(cmds, "home")[0]!.title).toBe("Go to Ambient");
    expect(filterCommands(cmds, "developer").map((c) => c.title)).toEqual(["Simulate ticket.created (dev)"]);
  });
  it("requires every token to match", () => {
    expect(filterCommands(cmds, "morning brief").map((c) => c.title)).toEqual(["Start the morning brief"]);
    expect(filterCommands(cmds, "morning zebra")).toEqual([]);
  });
  it("falls back to in-order subsequence matching", () => {
    expect(scoreCommand(cmds[3]!, "swlt")).toBeGreaterThan(0);
    expect(scoreCommand(cmds[3]!, "tlws")).toBe(0);
  });
  it("respects the limit", () => {
    expect(filterCommands(cmds, "", 2)).toHaveLength(2);
  });
});
