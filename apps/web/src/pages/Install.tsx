import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Card } from "../components/ui";
import { EchoFace } from "../components/EchoFace";

interface InstallPrompt extends Event {
  prompt(): Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

function savedPrompt(): InstallPrompt | null {
  return ((window as unknown as { echoInstallPrompt?: InstallPrompt }).echoInstallPrompt ?? null) as InstallPrompt | null;
}

function isInstalled(): boolean {
  return (
    window.matchMedia?.("(display-mode: standalone)").matches ||
    (navigator as unknown as { standalone?: boolean }).standalone === true
  );
}

const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

/** /instalar: el link que se le manda a quien quiere Echo como app en el
 *  celular o la compu. Al abrirla, el inicio muestra el botón rojo "Grabar"
 *  a quien lo tiene habilitado (Dashboard, "Grabar ya"). */
export default function Install() {
  const [prompt, setPrompt] = useState<InstallPrompt | null>(savedPrompt);
  const [done, setDone] = useState(isInstalled);

  useEffect(() => {
    const onPrompt = (event: Event) => {
      event.preventDefault();
      setPrompt(event as InstallPrompt);
    };
    const onInstalled = () => setDone(true);
    window.addEventListener("beforeinstallprompt", onPrompt);
    window.addEventListener("appinstalled", onInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onPrompt);
      window.removeEventListener("appinstalled", onInstalled);
    };
  }, []);

  const install = async () => {
    if (!prompt) return;
    await prompt.prompt();
    const choice = await prompt.userChoice.catch(() => null);
    if (choice?.outcome === "accepted") setDone(true);
    setPrompt(null);
  };

  return (
    <div className="mx-auto max-w-lg px-6 py-10">
      <div className="mb-6 flex items-center gap-3">
        <EchoFace mood="done" size={44} />
        <h1 className="text-2xl font-semibold tracking-tight text-ink-900">Echo en tu pantalla de inicio</h1>
      </div>
      <Card className="space-y-4 p-6">
        {done ? (
          <>
            <p className="text-base text-ink-700">Echo ya está instalada. Abrila desde el ícono y tocá el botón rojo para grabar.</p>
            <Link to="/" className="inline-block rounded-2xl bg-ink-900 px-5 py-2.5 text-sm font-medium text-white">
              Ir al inicio
            </Link>
          </>
        ) : prompt ? (
          <>
            <p className="text-base text-ink-700">Un toque y queda como app: la abrís y está el botón rojo para grabar.</p>
            <button
              onClick={install}
              className="w-full rounded-2xl bg-red-600 px-5 py-4 text-lg font-semibold text-white shadow hover:bg-red-700"
            >
              Instalar Echo
            </button>
          </>
        ) : isIOS ? (
          <>
            <p className="text-base text-ink-700">En el iPhone se instala desde Safari, en tres pasos:</p>
            <ol className="list-decimal space-y-2 pl-5 text-base text-ink-700">
              <li>Abrí este link en <strong>Safari</strong> (si estás en otra app, tocá ··· y "Abrir en Safari").</li>
              <li>Tocá el botón <strong>Compartir</strong> (el cuadrado con la flecha hacia arriba).</li>
              <li>Elegí <strong>Agregar a inicio</strong> y después <strong>Agregar</strong>.</li>
            </ol>
            <p className="text-sm text-ink-500">Queda el ícono de Echo: lo abrís y tocás el botón rojo para grabar.</p>
          </>
        ) : (
          <>
            <p className="text-base text-ink-700">
              En Chrome: menú <strong>⋮</strong> → <strong>Instalar Echo</strong> (o "Agregar a la pantalla principal").
            </p>
            <p className="text-sm text-ink-500">Queda el ícono de Echo: lo abrís y tocás el botón rojo para grabar.</p>
          </>
        )}
      </Card>
    </div>
  );
}
