"use client";

import type { EvidenceRecord } from "@/lib/api";

/** Root-cause text with each [evidence-id] citation rendered as a clickable chip. */
export function CitedText({
  text,
  pool,
  onOpen,
}: {
  text: string;
  pool: Record<string, EvidenceRecord>;
  onOpen: (id: string) => void;
}) {
  const parts = text.split(/(\[[^[\]]+\])/g);
  return (
    <p className="leading-7 text-slate-800">
      {parts.map((part, i) => {
        const m = part.match(/^\[([^[\]]+)\]$/);
        if (!m) return <span key={i}>{part}</span>;
        return <EvidenceChip key={i} id={m[1]} known={m[1] in pool} onOpen={onOpen} />;
      })}
    </p>
  );
}

export function EvidenceChip({
  id,
  known,
  onOpen,
}: {
  id: string;
  known: boolean;
  onOpen: (id: string) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onOpen(id)}
      title={known ? "Open the cited record" : "Not found in the tool results"}
      className={`mx-0.5 inline-flex max-w-full items-center rounded px-1.5 py-0.5 align-baseline font-mono text-[11px] leading-4 ring-1 ring-inset transition ${
        known
          ? "bg-indigo-50 text-indigo-800 ring-indigo-200 hover:bg-indigo-100"
          : "bg-red-50 text-red-700 ring-red-200"
      }`}
    >
      <span className="truncate">{id}</span>
    </button>
  );
}

/** Side panel showing the exact record behind an evidence ID. */
export function EvidenceDrawer({
  record,
  id,
  onClose,
}: {
  record: EvidenceRecord | undefined;
  id: string | null;
  onClose: () => void;
}) {
  if (!id) return null;
  const rows = record ? Object.entries(record.data) : [];
  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-slate-900/20" onClick={onClose}>
      <aside
        className="h-full w-full max-w-lg overflow-y-auto bg-white p-6 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
              {record?.source ?? "Unknown source"}
            </p>
            <h2 className="mt-1 break-all font-mono text-sm text-slate-900">{id}</h2>
          </div>
          <button onClick={onClose} className="rounded-md px-2 py-1 text-sm text-slate-500 hover:bg-slate-100">
            Close
          </button>
        </div>
        {record ? (
          <>
            <pre className="mt-5 whitespace-pre-wrap rounded-lg bg-slate-900 p-4 font-mono text-xs leading-5 text-slate-100">
              {record.text}
            </pre>
            {rows.length > 0 && (
              <table className="mt-5 w-full text-sm">
                <tbody className="divide-y divide-slate-100">
                  {rows.map(([k, v]) => (
                    <tr key={k}>
                      <td className="py-1.5 pr-4 font-mono text-xs text-slate-500">{k}</td>
                      <td className="py-1.5 font-mono text-xs break-all text-slate-900">
                        {typeof v === "object" ? JSON.stringify(v) : String(v)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        ) : (
          <p className="mt-5 text-sm text-red-700">No tool returned this record.</p>
        )}
      </aside>
    </div>
  );
}
