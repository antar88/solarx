import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Send, Sparkles } from "lucide-react";
import { api } from "../api";

interface Msg {
  role: "user" | "assistant";
  text: string;
}

const SUGGESTIONS = [
  "Com milloraria l'autoconsum si instal·lés bateries?",
  "Cal netejar les plaques? Què diu la tendència de rendiment?",
  "Quanta energia vaig exportar el mes passat i quant en vaig importar?",
  "Val la pena ampliar la instal·lació amb més plaques?",
];

export function Chat() {
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sessionRef = useRef<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy]);

  async function send(text: string) {
    const message = text.trim();
    if (!message || busy) return;
    setError(null);
    setInput("");
    setMessages((m) => [...m, { role: "user", text: message }]);
    setBusy(true);
    try {
      const res = await api.chat(message, sessionRef.current);
      sessionRef.current = res.chat_session_id;
      setMessages((m) => [...m, { role: "assistant", text: res.reply }]);
    } catch (e) {
      const status = e instanceof Error ? e.message : "";
      if (status.includes("429")) {
        setError("Has arribat al límit de missatges; prova-ho més tard.");
      } else if (status.includes("502") || status.includes("504")) {
        setError(
          "L'assistent ha trigat massa a respondre. Prova-ho de nou amb una pregunta més concreta o demana una resposta breu.",
        );
      } else {
        setError("L'assistent no ha pogut respondre. Torna-ho a provar.");
      }
      setInput(message); // keep the question so retrying is one click
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col" style={{ height: "calc(100vh - 180px)" }}>
      <div className="flex-1 overflow-y-auto pr-1">
        {messages.length === 0 && (
          <div className="max-w-lg mx-auto text-center mt-10">
            <div className="mx-auto grid place-items-center w-12 h-12 rounded-2xl bg-primary/15 text-primary mb-3">
              <Sparkles size={24} />
            </div>
            <h2 className="text-lg font-semibold mb-1">Pregunta sobre la teva instal·lació</h2>
            <p className="text-sm text-muted mb-6">
              L'assistent coneix les teves dades reals: producció, rendiment, degradació i
              autoconsum.
            </p>
            <div className="flex flex-col gap-2">
              {SUGGESTIONS.map((s) => (
                <button
                  key={s}
                  onClick={() => send(s)}
                  className="text-left text-sm rounded-xl border border-border bg-card px-4 py-2.5 hover:border-primary/50 transition-colors"
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="flex flex-col gap-3 max-w-3xl">
          {messages.map((m, i) =>
            m.role === "user" ? (
              <div
                key={i}
                className="self-end max-w-[85%] rounded-2xl px-4 py-3 text-sm leading-relaxed whitespace-pre-wrap bg-primary/15 border border-primary/20"
              >
                {m.text}
              </div>
            ) : (
              <div
                key={i}
                className="chat-md self-start max-w-[95%] rounded-2xl px-4 py-3 text-sm leading-relaxed bg-card border border-border"
              >
                <Markdown remarkPlugins={[remarkGfm]}>{m.text}</Markdown>
              </div>
            ),
          )}
          {busy && (
            <div className="self-start rounded-2xl px-4 py-3 bg-card border border-border flex items-center gap-3">
              <span className="inline-flex gap-1.5">
                {[0, 1, 2].map((i) => (
                  <span
                    key={i}
                    className="w-1.5 h-1.5 rounded-full bg-muted animate-bounce"
                    style={{ animationDelay: `${i * 150}ms` }}
                  />
                ))}
              </span>
              <span className="text-xs text-muted">
                Analitzant les teves dades… les anàlisis llargues poden trigar un parell de minuts
              </span>
            </div>
          )}
          {error && <p className="text-sm text-neg">{error}</p>}
        </div>
        <div ref={bottomRef} />
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
        className="mt-3 flex gap-2 max-w-3xl"
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Escriu una pregunta…"
          disabled={busy}
          className="flex-1 rounded-xl border border-border bg-card px-4 py-2.5 text-sm outline-none focus:border-primary disabled:opacity-60"
        />
        <button
          type="submit"
          disabled={busy || !input.trim()}
          className="grid place-items-center w-11 rounded-xl bg-primary text-black disabled:opacity-40 transition"
          title="Envia"
        >
          <Send size={17} />
        </button>
      </form>
    </div>
  );
}
