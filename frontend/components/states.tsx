export function Loading({ label = "Loading…" }: { label?: string }) {
  return <p className="py-12 text-center text-sm text-slate-500">{label}</p>;
}

export function ErrorBox({ message }: { message: string }) {
  return (
    <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
      {message}
      {message.includes("Failed to fetch") && (
        <span className="block pt-1 text-red-700">
          Is the backend running? Start it with <code className="font-mono">make dev</code>.
        </span>
      )}
    </div>
  );
}
