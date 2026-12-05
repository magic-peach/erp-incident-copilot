import type { RowDiff } from "@/lib/api";

function show(v: unknown): string {
  if (v === undefined) return "";
  if (v === "") return "∅";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

/** Field-level before/after view of the rows a change set touches. */
export function DiffView({ diffs }: { diffs: RowDiff[] }) {
  return (
    <div className="space-y-3">
      {diffs.map((d, i) => {
        const fields = Array.from(new Set([...Object.keys(d.before ?? {}), ...Object.keys(d.after ?? {})]));
        const kind = d.before === null ? "insert" : d.after === null ? "delete" : "update";
        return (
          <div key={i} className="overflow-hidden rounded-lg ring-1 ring-slate-200">
            <div className="flex items-center gap-2 bg-slate-50 px-3 py-2 font-mono text-xs">
              <span
                className={`rounded px-1.5 py-0.5 font-semibold uppercase ${
                  kind === "insert"
                    ? "bg-emerald-100 text-emerald-800"
                    : kind === "delete"
                      ? "bg-red-100 text-red-800"
                      : "bg-amber-100 text-amber-800"
                }`}
              >
                {kind}
              </span>
              <span className="text-slate-900">{d.table}</span>
              <span className="text-slate-500">
                {Object.entries(d.key)
                  .map(([k, v]) => `${k}=${v}`)
                  .join(", ")}
              </span>
            </div>
            <table className="w-full font-mono text-xs">
              <tbody className="divide-y divide-slate-100">
                {fields.map((f) => {
                  const before = d.before ? show(d.before[f]) : "";
                  const after = d.after ? show(d.after[f]) : "";
                  const changed = before !== after;
                  return (
                    <tr key={f} className={changed ? "bg-amber-50/40" : ""}>
                      <td className="w-40 px-3 py-1.5 text-slate-500">{f}</td>
                      <td className={`px-3 py-1.5 ${changed && d.before ? "text-red-700 line-through" : "text-slate-600"}`}>
                        {before}
                      </td>
                      <td className={`px-3 py-1.5 ${changed ? "font-semibold text-emerald-700" : "text-slate-600"}`}>
                        {after}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        );
      })}
    </div>
  );
}
