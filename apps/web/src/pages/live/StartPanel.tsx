import { Select } from "../../components/Select";
import { RecordToggle } from "../../components/RecordToggle";
import { ChoiceCards, PillSwitch, SettingRow, SettingsGroup } from "../../components/SettingRows";
import { Button, Spinner } from "../../components/ui";
import { EchoFace } from "../../components/EchoFace";
import { canCaptureSystemAudio } from "../../lib/audio";
import type { BridgeHealth } from "../../lib/bridge";

export type EngineMode = "bridge" | "cloud";

/** Antes de iniciar: micrófono, grabar o no, audio de la llamada, dónde se transcribe y el botón de iniciar. */
export function StartPanel(props: {
  deviceId: string;
  setDeviceId: (id: string) => void;
  micDevices: MediaDeviceInfo[];
  recordingOn: boolean;
  setRecordAudio: (on: boolean) => void;
  recordingBusy: boolean;
  internal: boolean;
  captureSystem: boolean;
  chooseCaptureSystem: (on: boolean) => void;
  bridge: BridgeHealth | null | "checking";
  bridgeDot: string;
  engine: EngineMode;
  setEngine: (engine: EngineMode) => void;
  homeScreenApp: boolean;
  copyLiveLink: () => void;
  linkCopied: boolean;
  error: string | null;
  startOrAskVoice: () => void;
  starting: boolean;
}) {
  const {
    deviceId, setDeviceId, micDevices, recordingOn, setRecordAudio, recordingBusy, internal, captureSystem,
    chooseCaptureSystem, bridge, bridgeDot, engine, setEngine, homeScreenApp, copyLiveLink, linkCopied, error,
    startOrAskVoice, starting,
  } = props;
  return (
    <div className="mx-auto flex max-w-lg flex-col items-center gap-6 pt-[4vh] text-center sm:pt-[7vh]">
      <span className="flex h-20 w-20 items-center justify-center rounded-full bg-white text-ink-800 shadow-[0_1px_2px_rgba(16,24,40,0.06),0_8px_24px_-12px_rgba(16,24,40,0.18)]">
        <EchoFace mood="idle" size={44} />
      </span>
      <div>
        <h2 className="text-2xl font-semibold tracking-tight text-ink-900">Todo listo para empezar</h2>
        <p className="mt-1.5 text-sm text-ink-500">
          Avisales a los participantes que la reunión se transcribe.
        </p>
      </div>

      <div className="w-full space-y-3 text-left">
        <SettingsGroup>
          <div className="px-4 py-3.5">
            <Select
              label="Micrófono"
              value={deviceId}
              onChange={setDeviceId}
              options={[
                { value: "", label: "Micrófono predeterminado" },
                ...micDevices.map((device) => ({
                  value: device.deviceId,
                  label: device.label || `Micrófono ${device.deviceId.slice(0, 6)}`,
                })),
              ]}
            />
          </div>
          <RecordToggle checked={recordingOn} onChange={setRecordAudio} disabled={recordingBusy} internal={internal} />
          {canCaptureSystemAudio() ? (
            <SettingRow
              label="Incluir el audio de la llamada"
              hint={
                captureSystem ? (
                  "Meet, Zoom, Teams o Discord: tu voz y la de los demás quedan separadas."
                ) : (
                  <span className="text-amber-700">
                    ¿Es por Meet, Zoom, Teams o Discord? Activalo: si no, Echo escucha solo tu micrófono y no a
                    quienes están del otro lado.
                  </span>
                )
              }
              control={
                <PillSwitch
                  checked={captureSystem}
                  onChange={chooseCaptureSystem}
                  label="Incluir el audio de la llamada"
                />
              }
            />
          ) : (
            <SettingRow
              label="¿Reunión por Meet, Zoom o Teams?"
              hint="Este dispositivo no puede tomar el audio de la llamada. Ponela en altavoz cerca del micrófono, o grabá desde una computadora."
            />
          )}
        </SettingsGroup>

        {/* Solo si hay Echo Bridge en esta computadora: si no, la única
            opción es la nube y la pregunta sobra (en el celular, siempre). */}
        {bridge !== "checking" && bridge?.engine.available && (
        <div className="pt-1">
          <p className="mb-2 px-1 text-xs font-medium text-ink-500">Dónde se transcribe</p>
          <ChoiceCards
            ariaLabel="Dónde se transcribe"
            value={engine}
            onChange={setEngine}
            options={[
              {
                value: "cloud",
                title: "En la nube",
                hint: "El audio viaja cifrado al servicio que transcribe y Echo no se lo queda.",
              },
              {
                value: "bridge",
                title: (
                  <span className="flex items-center gap-1.5">
                    <span className={`h-2 w-2 rounded-full ${bridgeDot}`} />
                    Echo Bridge
                  </span>
                ),
                hint: "En tu computadora, con tu motor de voz: el audio no sale de ahí.",
              },
            ]}
          />
        </div>
        )}
      </div>

      {homeScreenApp && (
        <div className="w-full space-y-2 rounded-3xl border border-amber-200 bg-amber-50 p-4 text-left text-sm text-amber-900">
          <p>
            <strong>Estás en la app instalada.</strong> Acá el iPhone corta el micrófono si
            bloqueás la pantalla o cambiás de app (desde Safari no pasa).
          </p>
          <p>
            Mientras grabás, Echo deja la pantalla encendida; para que no se vea, usá{" "}
            <strong>Pantalla negra</strong>. Si necesitás bloquear el teléfono, abrí esta
            reunión en Safari.
          </p>
          <Button variant="soft" onClick={copyLiveLink} className="w-full">
            {linkCopied ? "Link copiado: pegalo en Safari" : "Copiar link para abrir en Safari"}
          </Button>
        </div>
      )}

      {/* Abajo y fijo en el celular, como la barra de acción de ElevenLabs. */}
      <div className="sticky bottom-0 -mx-6 w-[calc(100%+3rem)] bg-gradient-to-t from-[#fafbfc] via-[#fafbfc] to-transparent px-6 pb-[max(1rem,env(safe-area-inset-bottom))] pt-6 sm:static sm:mx-0 sm:w-full sm:bg-none sm:p-0">
        {error && (
          <p role="alert" className="animate-fade-up mb-3 rounded-2xl bg-red-50 px-3.5 py-2.5 text-sm text-red-700">
            {error}
          </p>
        )}
        <button
          type="button"
          onClick={startOrAskVoice}
          disabled={starting}
          className="flex w-full items-center justify-center gap-2 rounded-full bg-ink-900 py-3.5 text-[15px] font-semibold text-white transition-all duration-200 hover:bg-ink-700 active:scale-[0.99] disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent-500 sm:mx-auto sm:max-w-xs"
        >
          {starting ? <Spinner /> : <span className="h-2 w-2 rounded-full bg-red-500" aria-hidden />}
          {starting ? "Iniciando…" : "Iniciar reunión"}
        </button>
      </div>
    </div>
  );
}
