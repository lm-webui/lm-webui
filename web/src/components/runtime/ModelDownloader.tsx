/**
 * ModelDownloader — resolve a HuggingFace repo and download GGUF or MLX models.
 * GGUF: one card per bundle (main model + optional mmproj chosen by the resolver);
 * capability ([text] / [vision]) is derived from the files, not from which button was used.
 * All downloads run through the global DownloadsProvider so they survive modal/runtime
 * close and resync on reopen. MLX stays a simple inline download.
 */
import { useState, useEffect } from "react";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Loader2, Download, Search, HardDrive, Cpu, Clock } from "lucide-react";
import { toast } from "sonner";
import { notifyModelsChanged } from "@/features/models/modelEvents";
import { useDownloads } from "@/features/downloads/useDownloads";

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  modelType: "gguf" | "mlx";
  /** @deprecated GGUF is unified — text/vision is derived from the resolved bundle's capabilities. */
  variant?: "text" | "vision";
}

export default function ModelDownloader({ open, onOpenChange, modelType }: Props) {
  const [repoInput, setRepoInput] = useState("");
  const [resolving, setResolving] = useState(false);
  const [repoInfo, setRepoInfo] = useState<any>(null);
  const [mmprojChoice, setMmprojChoice] = useState<Record<string, string>>({});
  const [mlxDownloading, setMlxDownloading] = useState(false);
  const [mlxProgress, setMlxProgress] = useState(0);
  const { downloads, startDownload, startBundle, unreachable } = useDownloads();
  const BASE = import.meta.env.VITE_BACKEND_URL || "";
  const isGGUF = modelType === "gguf";
  const bundles: any[] = isGGUF ? (repoInfo?.bundles || []) : [];
  const activeDownloads = Object.values(downloads).filter(d => d.status === "queued" || d.status === "downloading");

  // Reset on each open — the modal is a single shared instance for gguf/mlx.
  useEffect(() => {
    if (open) {
      setRepoInput("");
      setRepoInfo(null);
      setMmprojChoice({});
      setMlxProgress(0);
    }
  }, [open]);

  const handleResolve = async () => {
    if (!repoInput.trim()) return;
    setResolving(true);
    setRepoInfo(null);
    setMmprojChoice({});
    try {
      if (isGGUF) {
        const res = await fetch(`${BASE}/api/models/resolve`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          credentials: "include",
          body: JSON.stringify({ input: repoInput.trim() }),
        });
        if (!res.ok) throw new Error(await res.text());
        setRepoInfo(await res.json());
      } else {
        const res = await fetch(`${BASE}/api/mlx/resolve`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          credentials: "include",
          body: JSON.stringify({ repo_id: repoInput.trim() }),
        });
        if (!res.ok) throw new Error("Repo not found");
        setRepoInfo(await res.json());
      }
    } catch (e: any) {
      toast.error(e.message || "Failed to resolve repo");
    } finally {
      setResolving(false);
    }
  };

  // Direct .gguf URL: single-file download.
  const handleDirectDownload = async () => {
    try {
      await startDownload(repoInfo.file_url, repoInfo.filename);
    } catch (e: any) {
      toast.error(e.message || "Download failed");
    }
  };

  // One bundle task: main GGUF + chosen mmproj (ambiguous repos use the dropdown pick).
  const handleBundleDownload = async (b: any) => {
    const picked = b.mmproj || (b.mmproj_ambiguous
      ? b.mmproj_options?.find((m: any) => m.filename === mmprojChoice[b.id])
      : null);
    const files = [b.main, ...(picked ? [picked] : [])].map((f: any) => ({
      file_url: f.url, filename: f.filename, size_bytes: f.size,
    }));
    try {
      await startBundle(files, b.id);
    } catch (e: any) {
      toast.error(e.message || "Download failed. Check your connection.");
    }
  };

  // MLX: simple inline download (not background-managed).
  const handleDownloadMLX = async () => {
    setMlxDownloading(true);
    setMlxProgress(30);
    try {
      const res = await fetch(`${BASE}/api/mlx/download`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ repo_id: repoInput.trim() }),
      });
      if (!res.ok) throw new Error("Download failed");
      const { task_id } = await res.json();
      const poll = setInterval(async () => {
        const s = await fetch(`${BASE}/api/mlx/download/status/${task_id}`, { credentials: "include" });
        const st = await s.json();
        const pct = st.progress || 0;
        setMlxProgress(pct);
        if (st.status === "completed" || st.status === "failed" || st.status === "exists") {
          clearInterval(poll);
          if (st.status === "completed") toast.success("Model downloaded");
          else if (st.status === "exists") toast.info("Model already exists");
          else toast.error(st.error || "Download failed");
          setMlxDownloading(false);
          notifyModelsChanged();
          onOpenChange(false);
        }
      }, 800);
    } catch (e: any) {
      toast.error(e.message || "Download failed");
      setMlxDownloading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg bg-neutral-100/90 dark:bg-zinc-900 border-zinc-200 dark:border-zinc-800 rounded-xl">
        <DialogTitle className="flex items-center gap-2 text-lg">
          {isGGUF ? <HardDrive className="h-5 w-5" /> : <Cpu className="h-5 w-5" />}
          Download {isGGUF ? "GGUF" : "MLX"} Model
        </DialogTitle>
        <DialogDescription>
          Enter a HuggingFace repo ID{isGGUF ? " or direct .gguf URL" : ""}
        </DialogDescription>

        <div className="-mt-1 text-xs text-muted-foreground">
          model reference:{" "}
          <a
            href={isGGUF
              ? "https://huggingface.co/models?library=gguf&sort=downloads"
              : "https://huggingface.co/models?pipeline_tag=text-generation&apps=mlx-lm&sort=trending&search=mlx"}
            target="_blank"
            rel="noreferrer"
            className="text-blue-500 hover:underline"
          >
            {isGGUF
              ? "huggingface.co/models (gguf)"
              : "huggingface.co/models (MLX · text-generation)"}
          </a>
        </div>

        <div className="flex gap-2">
          <input value={repoInput} onChange={(e) => setRepoInput(e.target.value)}
            placeholder={isGGUF ? "e.g. unsloth/gemma-3-4b-it-GGUF" : "e.g. mlx-community/Llama-3.2-3B-Instruct-4bit"}
            className="flex-1 rounded-xl border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-800 px-4 py-2 text-sm outline-none"
            onKeyDown={(e) => e.key === "Enter" && handleResolve()} />
          <Button onClick={handleResolve} disabled={resolving || !repoInput.trim()} size="sm" className="rounded-xl">
            {resolving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
            Resolve
          </Button>
        </div>

        {/* Direct .gguf URL */}
        {isGGUF && repoInfo?.type === "direct" && (
          <div className="p-2 rounded-lg border border-zinc-200 dark:border-zinc-700 flex items-center justify-between gap-2">
            <span className="min-w-0">
              <span className="text-sm truncate block">{repoInfo.filename}</span>
              <span className="text-xs text-zinc-500">{repoInfo.human_size}</span>
            </span>
            <Button size="sm" variant="outline" className="rounded-xl shrink-0" onClick={handleDirectDownload}>
              <Download className="h-3 w-3 mr-1" /> Download
            </Button>
          </div>
        )}

        {/* GGUF bundles: one card per main model, capability chips from resolved files */}
        {isGGUF && bundles.length > 0 && (
          <div className="space-y-2 max-h-72 overflow-y-auto">
            <p className="text-xs text-zinc-500">{bundles.length} models found</p>
            {bundles.map((b: any) => {
              const pickedMmproj = b.mmproj || (b.mmproj_ambiguous
                ? b.mmproj_options?.find((m: any) => m.filename === mmprojChoice[b.id])
                : null);
              const missingPick = b.mmproj_ambiguous && !pickedMmproj;
              return (
                <div key={b.id} className="p-2 rounded-lg border border-zinc-200 dark:border-zinc-700 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="text-sm truncate flex items-center gap-1.5">
                        <span className="truncate">{b.main.filename}</span>
                        {b.capabilities?.map((c: string) => (
                          <Badge key={c} variant={c === "vision" ? "default" : "outline"}
                            className={`text-[0.5rem] h-4 shrink-0 ${c === "vision" ? "bg-purple-100 text-purple-700 dark:bg-purple-900/40 dark:text-purple-300" : ""}`}>
                            {c}
                          </Badge>
                        ))}
                      </div>
                      <div className="text-xs text-zinc-500">
                        {b.human_size}{pickedMmproj ? ` · mmproj: ${pickedMmproj.filename}` : ""}
                      </div>
                    </div>
                    <Button size="sm" variant="outline" className="rounded-xl shrink-0"
                      onClick={() => handleBundleDownload(b)} disabled={missingPick}>
                      <Download className="h-3 w-3 mr-1" /> Download
                    </Button>
                  </div>
                  {b.mmproj_ambiguous && (
                    <select
                      aria-label={`mmproj for ${b.id}`}
                      value={mmprojChoice[b.id] || ""}
                      onChange={(e) => setMmprojChoice(prev => ({ ...prev, [b.id]: e.target.value }))}
                      className="w-full rounded-lg border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-800 px-2 py-1 text-xs">
                      <option value="">Select a vision projector…</option>
                      {b.mmproj_options.map((m: any) => (
                        <option key={m.filename} value={m.filename}>{m.filename}</option>
                      ))}
                    </select>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {/* MLX repo info */}
        {!isGGUF && repoInfo && (
          <div className="p-3 rounded-lg border border-zinc-200 dark:border-zinc-700">
            <div className="flex items-center gap-2 text-sm">
              <span className="font-medium">{repoInfo.repo_id}</span>
            </div>
            <Button size="sm" className="mt-3 rounded-xl" onClick={handleDownloadMLX} disabled={mlxDownloading}>
              {mlxDownloading ? <Loader2 className="h-4 w-4 animate-spin mr-1" /> : <Download className="h-4 w-4 mr-1" />}
              {mlxDownloading ? `Downloading ${mlxProgress.toFixed(0)}%` : "Download Model"}
            </Button>
          </div>
        )}

        {/* Active GGUF downloads (global, survives modal close) */}
        {activeDownloads.length > 0 && (
          <div className="space-y-2">
            <p className="text-xs font-medium text-zinc-500">Downloads</p>
            {activeDownloads.map((d) => (
              <div key={d.task_id} className="flex items-center gap-2 text-xs text-zinc-500">
                <span className="w-36 truncate shrink-0">{d.filename}</span>
                {d.status === "queued" ? (
                  <span className="flex items-center gap-1 text-amber-600">
                    <Clock className="h-3 w-3" /> In queue: another model is downloading
                  </span>
                ) : (
                  <>
                    <div className="flex-1 h-1.5 rounded-full bg-zinc-200 dark:bg-zinc-700 overflow-hidden">
                      <div className="h-full rounded-full bg-zinc-500 transition-all" style={{ width: `${Math.max(d.progress || 0, 2)}%` }} />
                    </div>
                    <span>{Math.round(d.progress || 0)}%</span>
                  </>
                )}
              </div>
            ))}
          </div>
        )}

        {unreachable && (
          <p className="text-xs text-amber-600">
            Backend unreachable. Download progress may be stale.
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}
