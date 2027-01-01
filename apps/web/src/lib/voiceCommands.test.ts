import { describe, expect, it } from "vitest";
import { isBackchannel, parseVoiceCommand, partialCommand } from "./voiceCommands";

describe("duplex voice commands", () => {
  it("understands conversation controls, with or without the wake word", () => {
    const cases: [string, ReturnType<typeof parseVoiceCommand>][] = [
      ["stop", "stop"], ["Okay stop.", "stop"], ["hey ayra, stop talking", "stop"], ["never mind", "stop"],
      ["wait", "pause"], ["hold on a second", null], ["hold on", "pause"], ["one sec", "pause"], ["just a moment", "pause"],
      ["continue", "resume"], ["go on", "resume"], ["okay, carry on", "resume"],
      ["repeat that", "repeat"], ["say that again please", "repeat"], ["sorry what", "repeat"],
      ["slower", "slower"], ["speak slower please", "slower"], ["slow down", "slower"], ["faster", "faster"],
      ["louder", "louder"], ["I can't hear you", "louder"], ["too loud", "quieter"],
      ["end the call", "endCall"], ["goodbye", "endCall"],
    ];
    for (const [t, want] of cases) expect([t, parseVoiceCommand(t)]).toEqual([t, want]);
  });

  it("leaves real requests alone", () => {
    for (const t of ["how do I stop my phone overheating", "continue the story about the dragon", "repeat after me: hello",
      "make the button go faster", "what's louder, a jet or a rocket"]) expect(parseVoiceCommand(t)).toBeNull();
  });

  it("acts on stop/pause in live partials", () => {
    expect(partialCommand("stop")).toBe("stop");
    expect(partialCommand("no wait")).toBe("pause");
    expect(partialCommand("what is the weather")).toBeNull();
  });

  it("treats listening signals as backchannels, not interruptions", () => {
    for (const t of ["mm-hmm", "yeah", "uh huh", "okay okay", "right, got it", "I see"]) expect(isBackchannel(t)).toBe(true);
    for (const t of ["yeah but what about Delhi", "stop", "okay tell me the weather"]) expect(isBackchannel(t)).toBe(false);
  });
});
