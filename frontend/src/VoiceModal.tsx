import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import type { ChatMessage } from './types';

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  0: SpeechRecognitionAlternativeLike;
  isFinal: boolean;
}

interface SpeechRecognitionEventLike {
  results: ArrayLike<SpeechRecognitionResultLike>;
}

interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  continuous: boolean;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
}

declare global {
  interface Window {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  }
}

interface VoiceModalProps {
  conversationId: string;
  awb: string;
  initialLang?: string;
  onClose: () => void;
  onTurnComplete: () => void;
}

const VOICE_LOCALES = [
  { code: 'en-IN', apiLang: 'en', label: 'English (IN)' },
  { code: 'hi-IN', apiLang: 'hi', label: 'Hindi / Hinglish (IN)' },
  { code: 'ta-IN', apiLang: 'ta', label: 'Tamil (IN)' },
];

function mapInitialLocale(lang?: string): string {
  if (!lang) return 'en-IN';
  const l = lang.toLowerCase();
  if (l === 'hi' || l === 'hinglish') return 'hi-IN';
  if (l === 'ta') return 'ta-IN';
  return 'en-IN';
}

export function VoiceModal({
  conversationId,
  awb,
  initialLang,
  onClose,
  onTurnComplete,
}: VoiceModalProps) {
  const [locale, setLocale] = useState<string>(mapInitialLocale(initialLang));
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [transcript, setTranscript] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ttsEnabled, setTtsEnabled] = useState(true);
  const [history, setHistory] = useState<Array<{ role: 'customer' | 'bot'; text: string; meta?: string }>>([]);

  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const speechSupported =
    typeof window !== 'undefined' &&
    Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);

  useEffect(() => {
    return () => {
      recognitionRef.current?.stop();
      if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel();
      }
    };
  }, []);

  const speak = (text: string, langCode: string) => {
    if (!ttsEnabled || typeof window === 'undefined' || !('speechSynthesis' in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = langCode;
    utter.rate = 1.0;
    utter.onstart = () => setSpeaking(true);
    utter.onend = () => setSpeaking(false);
    utter.onerror = () => setSpeaking(false);
    window.speechSynthesis.speak(utter);
  };

  const sendTranscript = async (textToSend: string) => {
    const trimmed = textToSend.trim();
    if (!trimmed) return;
    setSending(true);
    setError(null);
    const activeLocale = VOICE_LOCALES.find((v) => v.code === locale) ?? VOICE_LOCALES[0];

    setHistory((prev) => [...prev, { role: 'customer', text: trimmed, meta: activeLocale.code }]);
    setTranscript('');

    try {
      const res = await api.sendVoiceTurn(conversationId, trimmed, activeLocale.apiLang);
      const botMsgs: ChatMessage[] = (res.messages ?? []).filter(
        (m) => m.role !== 'customer' && m.direction !== 'inbound',
      );
      const replyText =
        botMsgs.length > 0
          ? botMsgs[botMsgs.length - 1].text
          : `State updated to ${res.state}`;

      setHistory((prev) => [
        ...prev,
        {
          role: 'bot',
          text: replyText,
          meta: `${res.state} · ${res.lang}/${res.script}${res.action_taken ? ` · ${res.action_taken}` : ''}`,
        },
      ]);
      speak(replyText, activeLocale.code);
      onTurnComplete();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to send voice turn');
    } finally {
      setSending(false);
    }
  };

  const startListening = () => {
    setError(null);
    if (!speechSupported) {
      setError('Web Speech API is not supported in this browser. Type a transcript below to simulate a voice turn.');
      return;
    }
    const Ctor = window.SpeechRecognition ?? window.webkitSpeechRecognition;
    if (!Ctor) return;

    const rec = new Ctor();
    rec.lang = locale;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    rec.continuous = false;

    let finalText = '';
    rec.onresult = (ev) => {
      let combined = '';
      for (let i = 0; i < ev.results.length; i += 1) {
        combined += ev.results[i][0].transcript;
        if (ev.results[i].isFinal) {
          finalText = combined;
        }
      }
      setTranscript(combined);
    };
    rec.onerror = (ev) => {
      setError(`Mic error: ${ev.error ?? 'unknown'}`);
      setListening(false);
    };
    rec.onend = () => {
      setListening(false);
      if (finalText.trim()) {
        void sendTranscript(finalText);
      }
    };

    recognitionRef.current = rec;
    setListening(true);
    rec.start();
  };

  const stopListening = () => {
    recognitionRef.current?.stop();
    setListening(false);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm">
      <div className="w-full max-w-xl overflow-hidden rounded-xl border border-[#1f2937] bg-[#121821] shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-[#1f2937] bg-[#0b0f14] px-5 py-3.5">
          <div className="flex items-center gap-3">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#86bc25]/15 text-[#86bc25]">
              <svg className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z" />
                <path strokeLinecap="round" strokeLinejoin="round" d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v4M8 23h8" />
              </svg>
            </span>
            <div>
              <h3 className="text-sm font-semibold text-white">Voice Fallback Simulator</h3>
              <p className="font-mono-id text-[11px] text-slate-400">
                AWB {awb} · Conv {conversationId.slice(0, 12)}
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded-lg px-2.5 py-1 text-xs text-slate-400 transition hover:bg-[#1f2937] hover:text-white"
          >
            Close
          </button>
        </div>

        {/* Controls */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1f2937] px-5 py-3">
          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-400">Locale:</label>
            <select
              value={locale}
              onChange={(e) => setLocale(e.target.value)}
              className="rounded-lg border border-[#1f2937] bg-[#0b0f14] px-2.5 py-1.5 text-xs text-slate-200 focus:border-[#86bc25] focus:outline-none"
            >
              {VOICE_LOCALES.map((v) => (
                <option key={v.code} value={v.code}>
                  {v.label} ({v.code})
                </option>
              ))}
            </select>
          </div>
          <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-300">
            <input
              type="checkbox"
              checked={ttsEnabled}
              onChange={(e) => setTtsEnabled(e.target.checked)}
              className="accent-[#86bc25]"
            />
            TTS playback ({speaking ? 'speaking...' : 'ready'})
          </label>
        </div>

        {/* Transcript History */}
        <div className="h-56 space-y-2.5 overflow-y-auto bg-[#0b0f14]/60 p-4">
          {history.length === 0 && (
            <div className="flex h-full flex-col items-center justify-center text-center text-xs text-slate-500">
              <p>Hold/click Push-to-Talk or type a spoken transcript below.</p>
              <p className="mt-1 text-[11px] text-slate-600">
                Calls <code className="font-mono-id text-slate-400">POST /api/voice/conversations/&#123;id&#125;/turn</code>
              </p>
            </div>
          )}
          {history.map((item, idx) => (
            <div
              key={idx}
              className={`flex ${item.role === 'customer' ? 'justify-end' : 'justify-start'}`}
            >
              <div
                className={`max-w-[82%] rounded-xl px-3.5 py-2 text-xs leading-relaxed ${
                  item.role === 'customer'
                    ? 'bg-[#86bc25]/20 text-emerald-100 border border-[#86bc25]/35'
                    : 'bg-[#17202c] text-slate-200 border border-[#1f2937]'
                }`}
              >
                <div>{item.text}</div>
                {item.meta && (
                  <div className="mt-1 font-mono-id text-[10px] text-slate-400">{item.meta}</div>
                )}
              </div>
            </div>
          ))}
        </div>

        {/* Error */}
        {error && (
          <div className="border-t border-amber-500/30 bg-amber-500/10 px-5 py-2 text-xs text-amber-300">
            {error}
          </div>
        )}

        {/* Mic + Manual Fallback */}
        <div className="space-y-3 border-t border-[#1f2937] bg-[#121821] p-4">
          <div className="flex items-center justify-center">
            <button
              type="button"
              onClick={listening ? stopListening : startListening}
              disabled={sending}
              className={`flex items-center gap-2 rounded-full px-6 py-2.5 text-xs font-semibold transition ${
                listening
                  ? 'animate-pulse bg-red-600 text-white shadow-lg shadow-red-600/30'
                  : 'bg-[#86bc25] text-[#0b0f14] hover:bg-[#76a61f]'
              } disabled:opacity-50`}
            >
              <span className={`h-2.5 w-2.5 rounded-full ${listening ? 'bg-white' : 'bg-[#0b0f14]'}`} />
              {listening ? 'Stop Listening' : speechSupported ? 'Push to Talk' : 'Mic Unavailable (Use Text)'}
            </button>
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void sendTranscript(transcript);
            }}
            className="flex gap-2"
          >
            <input
              type="text"
              value={transcript}
              onChange={(e) => setTranscript(e.target.value)}
              placeholder="Spoken transcript (e.g. Kal shaam ko delivery kar do)"
              className="flex-1 rounded-lg border border-[#1f2937] bg-[#0b0f14] px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-[#86bc25] focus:outline-none"
            />
            <button
              type="submit"
              disabled={sending || !transcript.trim()}
              className="rounded-lg border border-[#86bc25]/40 bg-[#86bc25]/15 px-4 py-2 text-xs font-medium text-[#86bc25] transition hover:bg-[#86bc25]/25 disabled:opacity-40"
            >
              {sending ? 'Sending...' : 'Send Turn'}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
