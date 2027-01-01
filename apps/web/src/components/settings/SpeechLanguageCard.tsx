/** Settings → Voice: the language AYRA listens and speaks in. "Auto" follows the language the user speaks (after two
 *  confident utterances in it); any other choice pins the browser recogniser and the spoken language.
 *  Stored in this browser (localStorage), not on the server. */
import { useEffect, useState } from "react";
import {
  SPEECH_LANGS,
  currentSpeechLang,
  getSpeechLangPref,
  setSpeechLangPref,
  speechLangLabel,
  subscribeSpeechLang,
  type SpeechLangPref,
} from "../../lib/speechLang";
import { cx } from "../ui";
import { Card, Row, inputCls } from "./kit";

export function SpeechLanguageCard() {
  const [pref, setPref] = useState<SpeechLangPref>(() => getSpeechLangPref());
  const [current, setCurrent] = useState<string | null>(() => currentSpeechLang());

  useEffect(
    () =>
      subscribeSpeechLang((p, cur) => {
        setPref(p);
        setCurrent(cur);
      }),
    [],
  );

  const description =
    pref === "auto"
      ? `Following you — now ${speechLangLabel(current)}. Speak two sentences in another language and AYRA switches to it.`
      : `AYRA listens for ${speechLangLabel(pref)} and answers in it. Replies written in another script are still read in that script’s language.`;

  return (
    <Card title="Language">
      <Row label="Speech language" description={description} htmlFor="speech-lang">
        <select
          id="speech-lang"
          value={pref}
          onChange={(e) => setSpeechLangPref(e.target.value as SpeechLangPref)}
          className={cx(inputCls, "sm:w-72")}
        >
          {SPEECH_LANGS.map((l) => (
            <option key={l.id} value={l.id}>
              {l.native ? `${l.label} · ${l.native}` : l.label}
            </option>
          ))}
        </select>
      </Row>
    </Card>
  );
}

export default SpeechLanguageCard;
