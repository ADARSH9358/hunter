"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, FileText, Loader2, MapPin, Play, Square, UploadCloud } from "lucide-react";
import { toast } from "sonner";
import { PageHeader } from "@/components/common";
import { SearchProgress } from "@/components/run-panel";
import { Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle, Input, Label, NativeSelect, Switch } from "@/components/ui";
import { useSearchRun } from "@/hooks/use-search";
import { api, ApiError } from "@/lib/api";
import type { LocationOptions, LocationSource, Profile } from "@/lib/types";
import { cn, fmtDate } from "@/lib/utils";

const MAX_MB = 5;
const AGES = [1, 3, 7, 15, 30] as const;

type ResumeRow = { id: number; filename: string; uploaded_at: string; is_active: boolean };

/** Whether a platform can run for this search, and why not. */
function availability(s: LocationSource, includeRemote: boolean, country: string): { ok: boolean; why?: string } {
  if (!s.configured) return { ok: false, why: "needs API key" };
  if (!s.covers_country) return { ok: false, why: `not in ${country}` };
  if (s.remote_only && !includeRemote) return { ok: false, why: "remote jobs only" };
  return { ok: true };
}

function ResumeCard() {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const history = useQuery({ queryKey: ["resume-history"], queryFn: () => api<ResumeRow[]>("/resume/history") });
  const profile = useQuery({ queryKey: ["profile"], queryFn: () => api<Profile>("/resume/profile"), retry: false });
  const active = history.data?.find((r) => r.is_active);

  const upload = useMutation({
    mutationFn: (f: File) => {
      const fd = new FormData();
      fd.append("file", f);
      return api<Profile>("/resume/upload", { method: "POST", body: fd });
    },
    onSuccess: (p) => {
      qc.invalidateQueries();
      toast.success("Resume analysed", { description: `${p.skills.length} skills · ${p.experience_level ?? ""}` });
    },
    onError: (e) => toast.error((e as Error).message),
  });

  const pick = (f?: File | null) => {
    if (!f) return;
    if (!/\.(pdf|docx)$/i.test(f.name)) return toast.error("Please upload a PDF or DOCX file");
    if (f.size > MAX_MB * 1024 * 1024) return toast.error(`File is larger than ${MAX_MB} MB`);
    upload.mutate(f);
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">1. Your resume</CardTitle>
        <CardDescription>Search keywords and match scores come from this resume.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {active && profile.data && (
          <div className="flex items-start gap-3 rounded-lg border bg-accent/30 p-3">
            <FileText className="mt-0.5 h-5 w-5 shrink-0 text-primary" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{active.filename}</p>
              <p className="text-xs text-muted-foreground">
                Uploaded {fmtDate(active.uploaded_at)} · {profile.data.skills.length} skills
                {profile.data.experience_level ? ` · ${profile.data.experience_level}` : ""}
              </p>
              {profile.data.job_roles.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1">
                  {profile.data.job_roles.slice(0, 4).map((r) => (
                    <Badge key={r} variant="secondary">
                      {r}
                    </Badge>
                  ))}
                </div>
              )}
            </div>
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" />
          </div>
        )}
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDrag(true);
          }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDrag(false);
            pick(e.dataTransfer.files?.[0]);
          }}
          onClick={() => !upload.isPending && input.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && input.current?.click()}
          className={cn(
            "flex cursor-pointer flex-col items-center justify-center gap-1.5 rounded-lg border-2 border-dashed p-5 text-center transition-colors",
            drag ? "border-primary bg-primary/5" : "hover:bg-muted/50",
          )}
        >
          {upload.isPending ? <Loader2 className="h-6 w-6 animate-spin text-primary" /> : <UploadCloud className="h-6 w-6 text-muted-foreground" />}
          <p className="text-sm font-medium">{upload.isPending ? "Analysing resume…" : active ? "Upload a different resume" : "Upload your resume"}</p>
          <p className="text-xs text-muted-foreground">PDF or DOCX, up to {MAX_MB} MB</p>
          <input ref={input} type="file" accept=".pdf,.docx" className="hidden" onChange={(e) => pick(e.target.files?.[0])} />
        </div>
      </CardContent>
    </Card>
  );
}

export default function LocationSearchPage() {
  const { session, running, logs, stop, track } = useSearchRun();
  const [country, setCountry] = useState("India");
  const [city, setCity] = useState("");
  const [includeRemote, setIncludeRemote] = useState(false);
  const [days, setDays] = useState<number>(7);
  const [selected, setSelected] = useState<Set<string> | null>(null);

  const opts = useQuery({
    queryKey: ["location-options", country],
    queryFn: () => api<LocationOptions>("/search/location/options", { query: { country } }),
  });
  const hasResume = useQuery({ queryKey: ["profile"], queryFn: () => api<Profile>("/resume/profile"), retry: false });
  const sources = useMemo(() => opts.data?.sources ?? [], [opts.data]);
  const cities = opts.data?.cities[country] ?? [];

  // default: every platform that can run is ticked; re-evaluated when the country / remote choice changes
  useEffect(() => {
    if (sources.length) setSelected(new Set(sources.filter((s) => availability(s, includeRemote, country).ok).map((s) => s.key)));
  }, [sources, includeRemote, country]);

  const usable = sources.filter((s) => availability(s, includeRemote, country).ok);
  const chosen = usable.filter((s) => selected?.has(s.key));
  const paidChosen = chosen.filter((s) => s.paid);
  const place = city.trim() ? `${city.trim()}, ${country}` : country;

  const start = useMutation({
    mutationFn: () =>
      api<{ search_id: number }>("/search/location", {
        method: "POST",
        body: JSON.stringify({
          country,
          city: city.trim() || null,
          include_remote: includeRemote,
          posted_within_days: days,
          sources: chosen.map((s) => s.key),
        }),
      }),
    onSuccess: (d) => {
      track(d.search_id);
      toast.success(`Searching ${chosen.length} platforms for jobs in ${place}`);
    },
    onError: (e) => {
      const err = e as ApiError;
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const existing = (err.data as any)?.detail?.search_id;
      if (err.status === 409 && existing) {
        track(existing);
        toast.info("A search is already running — showing its progress.");
      } else toast.error(err.message);
    },
  });

  const toggle = (key: string) =>
    setSelected((prev) => {
      const next = new Set(prev ?? []);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const loc = session?.config?.location_search;
  const resultsHref = session ? `/jobs?search=${session.id}` : "/jobs";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Search by location"
        description="Pick a country and city. Every job platform is searched for openings there that match your resume; jobs from other places are left out."
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
        <div className="space-y-6">
          <ResumeCard />

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <MapPin className="h-4 w-4" /> 2. Location
              </CardTitle>
              <CardDescription>Leave the city empty to search the whole country.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="country">Country</Label>
                  <NativeSelect
                    id="country"
                    value={country}
                    onChange={(e) => {
                      setCountry(e.target.value);
                      setCity("");
                    }}
                  >
                    {(opts.data?.countries ?? ["India"]).map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </NativeSelect>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="city">City</Label>
                  <Input id="city" list="city-list" value={city} maxLength={80} onChange={(e) => setCity(e.target.value)} placeholder={`Any city in ${country}`} />
                  <datalist id="city-list">
                    {cities.map((c) => (
                      <option key={c} value={c} />
                    ))}
                  </datalist>
                </div>
              </div>
              {cities.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {cities.slice(0, 12).map((c) => (
                    <button
                      key={c}
                      type="button"
                      onClick={() => setCity(city === c ? "" : c)}
                      className={cn(
                        "rounded-full border px-2.5 py-1 text-xs font-medium transition-colors",
                        city === c ? "border-primary bg-primary/10 text-primary" : "text-muted-foreground hover:bg-muted",
                      )}
                    >
                      {c}
                    </button>
                  ))}
                </div>
              )}
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <Label htmlFor="age">Posted within</Label>
                  <NativeSelect id="age" value={days} onChange={(e) => setDays(Number(e.target.value))}>
                    {AGES.map((d) => (
                      <option key={d} value={d}>
                        {d === 1 ? "24 hours" : `${d} days`}
                      </option>
                    ))}
                  </NativeSelect>
                </div>
                <div className="flex items-center justify-between gap-3 rounded-lg border p-3">
                  <div>
                    <p className="text-sm font-medium">Include remote jobs</p>
                    <p className="text-xs text-muted-foreground">Open to candidates in {country}</p>
                  </div>
                  <Switch checked={includeRemote} onCheckedChange={setIncludeRemote} />
                </div>
              </div>
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardHeader className="flex-row items-start justify-between gap-4">
            <div>
              <CardTitle className="text-base">3. Platforms</CardTitle>
              <CardDescription>
                {chosen.length} of {sources.length} selected
              </CardDescription>
            </div>
            <div className="flex gap-2">
              <Button size="sm" variant="outline" onClick={() => setSelected(new Set(usable.map((s) => s.key)))}>
                All
              </Button>
              <Button size="sm" variant="outline" onClick={() => setSelected(new Set())}>
                None
              </Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-2">
            {opts.isLoading && <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />}
            {opts.isError && (
              <p className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm text-destructive">
                Couldn’t load the platform list from the backend. If you just updated the app, restart the
                backend server (it is still running the old code), then reload this page.
              </p>
            )}
            {sources.map((s) => {
              const a = availability(s, includeRemote, country);
              const on = a.ok && !!selected?.has(s.key);
              return (
                <label
                  key={s.key}
                  title={s.notes}
                  className={cn(
                    "flex items-start gap-3 rounded-lg border p-2.5 text-sm transition-colors",
                    a.ok ? "cursor-pointer hover:bg-muted/50" : "opacity-55",
                    on && "border-primary/50 bg-primary/5",
                  )}
                >
                  <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[hsl(var(--primary))]" checked={on} disabled={!a.ok} onChange={() => toggle(s.key)} />
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium leading-snug">{s.name}</span>
                    <span className="mt-1 flex flex-wrap gap-1">
                      {a.ok ? <Badge variant="success">ready</Badge> : <Badge variant="muted">{a.why}</Badge>}
                      {s.paid && <Badge variant="warning">paid per result (Apify)</Badge>}
                    </span>
                  </span>
                </label>
              );
            })}
            {sources.some((s) => !s.configured) && (
              <p className="pt-1 text-xs text-muted-foreground">
                Platforms marked “needs API key” turn on once their key is added to <code>backend/.env</code> (see README → Job sources).
              </p>
            )}
          </CardContent>
        </Card>
      </div>

      <Card className="relative overflow-hidden">
        <div className="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-gradient-to-br from-indigo-500/20 to-fuchsia-500/20 blur-3xl" />
        <div className="relative p-6">
          <div className="flex flex-col gap-5 md:flex-row md:items-center">
            <div className="flex-1">
              <h2 className="text-lg font-semibold">
                {running && loc ? `Searching ${[loc.city, loc.country].filter(Boolean).join(", ")}` : `Find jobs in ${place}`}
              </h2>
              <p className="mt-1 text-sm text-muted-foreground">
                {running
                  ? session?.current_step
                  : `${chosen.length} platforms · posted in the last ${days === 1 ? "24 hours" : `${days} days`}${includeRemote ? " · remote jobs included" : ""}`}
              </p>
              {!running && paidChosen.length > 0 && (
                <p className="mt-1 text-xs text-muted-foreground">
                  {paidChosen.length} paid platforms selected: each search uses roughly US$0.50–1 of Apify credit (billed per job found) and takes 3–6 minutes.
                </p>
              )}
            </div>
            {running ? (
              <Button size="xl" variant="outline" onClick={() => stop.mutate()} disabled={stop.isPending || session?.cancel_requested}>
                <Square className="fill-current" /> {session?.cancel_requested ? "Stopping…" : "Stop"}
              </Button>
            ) : (
              <Button
                size="xl"
                variant="gradient"
                className="min-w-[180px]"
                onClick={() => start.mutate()}
                disabled={start.isPending || !chosen.length || !hasResume.data}
                title={!hasResume.data ? "Upload your resume first" : undefined}
              >
                {start.isPending ? <Loader2 className="animate-spin" /> : <Play className="fill-current" />}
                Search {city.trim() || country}
              </Button>
            )}
          </div>
          {session && <SearchProgress session={session} running={running} logs={logs} resultsHref={resultsHref} />}
        </div>
      </Card>
    </div>
  );
}
