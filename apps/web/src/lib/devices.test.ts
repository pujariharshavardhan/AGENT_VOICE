import { beforeEach, describe, expect, it } from "vitest";
import { _resetDevicesForTest, listDevices, micConstraints, resolveDevice, type MediaDevicesLike } from "./devices";
import { setMicDevice, useAudioPrefs } from "../store/audioPrefs";

const list = [
  { id: "default", label: "Default - Headset Mic" },
  { id: "aaa", label: "Headset Mic (USB)" },
  { id: "bbb", label: "Laptop Microphone Array" },
];

describe("resolveDevice", () => {
  it("no saved choice → default, no fallback", () => {
    expect(resolveDevice(null, list)).toMatchObject({ id: null, matchedBy: "default", fallback: false });
  });

  it("matches by id first", () => {
    expect(resolveDevice({ id: "bbb", label: "Headset Mic (USB)" }, list)).toMatchObject({ id: "bbb", matchedBy: "id", fallback: false });
  });

  it("falls back to the label when the id changed (re-enumeration / cleared site data)", () => {
    expect(resolveDevice({ id: "old-id", label: "headset mic (usb) " }, list)).toMatchObject({ id: "aaa", matchedBy: "label", fallback: false });
  });

  it("unplugged device → default with fallback reported", () => {
    expect(resolveDevice({ id: "gone", label: "Blue Yeti" }, list)).toMatchObject({ id: null, matchedBy: "default", fallback: true });
  });

  it("an unverifiable list (no permission: empty ids) keeps the saved id", () => {
    const hidden = [{ id: "", label: "" }];
    expect(resolveDevice({ id: "aaa", label: "Headset" }, hidden)).toMatchObject({ id: "aaa", matchedBy: "unverified", fallback: false });
    expect(resolveDevice({ id: "aaa", label: "Headset" }, [])).toMatchObject({ id: "aaa", fallback: false });
  });

  it("never label-matches the virtual default entry", () => {
    expect(resolveDevice({ id: "x", label: "Default - Headset Mic" }, list)).toMatchObject({ id: null, fallback: true });
  });
});

describe("micConstraints", () => {
  beforeEach(() => {
    _resetDevicesForTest();
    useAudioPrefs.setState({ micDevice: null, speakerDevice: null });
  });

  it("default mic: processing on, no deviceId", () => {
    const c = micConstraints();
    expect(c).toEqual({ echoCancellation: true, noiseSuppression: true, autoGainControl: true });
  });

  it("uses the saved mic as an ideal (not exact) constraint", () => {
    setMicDevice({ id: "aaa", label: "Headset" });
    expect(micConstraints().deviceId).toEqual({ ideal: "aaa" });
    expect(micConstraints(null).deviceId).toBeUndefined();
    expect(micConstraints("zzz").deviceId).toEqual({ ideal: "zzz" });
  });
});

describe("listDevices", () => {
  beforeEach(() => _resetDevicesForTest());

  function fake(labelsAfterPrompt: boolean) {
    let granted = false;
    let prompts = 0;
    const md: MediaDevicesLike = {
      enumerateDevices: async () => [
        { deviceId: granted ? "m1" : "", label: granted ? "Mic" : "", kind: "audioinput" },
        { deviceId: granted ? "s1" : "", label: granted ? "Speakers" : "", kind: "audiooutput" },
        { deviceId: "cam", label: "", kind: "videoinput" },
      ],
      getUserMedia: async () => {
        prompts++;
        granted = labelsAfterPrompt;
        return { getTracks: () => [{ stop() {} }] } as unknown as MediaStream;
      },
    };
    return { md, prompts: () => prompts };
  }

  it("filters to audio and asks for permission once when labels are empty", async () => {
    const f = fake(true);
    const l = await listDevices({ md: f.md });
    expect(l.inputs).toEqual([{ id: "m1", label: "Mic", kind: "audioinput" }]);
    expect(l.outputs).toHaveLength(1);
    expect(l.labelled).toBe(true);
    await listDevices({ md: f.md });
    expect(f.prompts()).toBe(1);
  });

  it("does not prompt when asked not to, and survives no mediaDevices", async () => {
    const f = fake(true);
    const l = await listDevices({ md: f.md, prompt: false });
    expect(f.prompts()).toBe(0);
    expect(l.labelled).toBe(false);
    expect(await listDevices({ md: null })).toEqual({ inputs: [], outputs: [], labelled: false });
  });
});
