import { useEffect, useRef, useState } from "react";

type Recognition = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: (event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void;
  onerror: (event: { error: string }) => void;
  onend: () => void;
  start(): void;
  abort(): void;
};
type RecognitionConstructor = new () => Recognition;
const browser = window as Window & {
  SpeechRecognition?: RecognitionConstructor;
  webkitSpeechRecognition?: RecognitionConstructor;
};
const Recognizer = browser.SpeechRecognition ?? browser.webkitSpeechRecognition;
const canSpeak = !!window.speechSynthesis && typeof SpeechSynthesisUtterance === "function";

export function useVoice(
  fillDraft: (message: string) => void,
  warn: (message: string) => void,
) {
  const active = useRef<Recognition | null>(null);
  const [listening, setListening] = useState(false);
  const [aloud, setAloud] = useState(false);

  useEffect(() => () => {
    const current = active.current;
    active.current = null;
    current?.abort();
    if (canSpeak) window.speechSynthesis.cancel();
  }, []);

  function stop() {
    const current = active.current;
    active.current = null;
    setListening(false);
    current?.abort();
  }

  // Dictation can only edit a draft. It has no access to Send or consent.
  function dictate() {
    if (!Recognizer) return;
    if (active.current) return stop();
    if (canSpeak) window.speechSynthesis.cancel();
    warn("");
    try {
      const mic = new Recognizer();
      mic.lang = "en-IN";
      mic.continuous = false;
      mic.interimResults = false;
      mic.onresult = (event) => {
        if (active.current !== mic) return;
        const text = event.results[0]?.[0]?.transcript.trim();
        if (text) fillDraft(text);
      };
      mic.onerror = (event) => {
        if (active.current !== mic) return;
        warn(event.error === "not-allowed"
          ? "Microphone access denied. Allow it in your browser or type instead."
          : "Could not hear a message. Try again or type instead.");
        stop();
      };
      mic.onend = () => {
        if (active.current === mic) {
          active.current = null;
          setListening(false);
        }
      };
      active.current = mic;
      setListening(true);
      mic.start();
    } catch {
      active.current = null;
      setListening(false);
      warn("Could not start the microphone. Please type instead.");
    }
  }

  function toggle() {
    if (aloud) window.speechSynthesis.cancel();
    setAloud(!aloud);
  }

  function read(text: string) {
    if (!aloud || !canSpeak || active.current || !text.trim()) return;
    const sentence = new SpeechSynthesisUtterance(text);
    sentence.lang = "en-IN";
    window.speechSynthesis.speak(sentence);
  }

  return { canDictate: !!Recognizer, canSpeak, listening, aloud, dictate, stop, toggle, read };
}
