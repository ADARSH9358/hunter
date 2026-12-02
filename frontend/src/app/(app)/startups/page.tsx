"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BadgeIndianRupee, ChevronLeft, ChevronRight, ExternalLink, Loader2, MapPin, Newspaper, RefreshCw, Rocket, Search, Sparkles, Users } from "lucide-react";
import { toast } from "sonner";
import { CompanyAvatar, EmptyState, PageHeader } from "@/components/common";
import { Badge, Button, Card, Input, NativeSelect, Skeleton } from "@/components/ui";
import { api } from "@/lib/api";
import type { Page, StartupRow, StartupsMeta } from "@/lib/types";
import { cn, fmtDate, safeHref, timeAgo } from "@/lib/utils";

const AGES = [
  ["3m", "Last 3 months"],
  ["6m", "Last 6 months"],
  ["1y", "Last year"],
  ["2y", "Last 2 years"],
  ["3y", "Last 3 years"],
  ["any", "Any time"],
] as const;

const SECTORS = ["AI", "Fintech", "SaaS", "Developer Tools", "B2B", "Healthcare", "Edtech", "Consumer", "Ecommerce", "Logistics", "Climate", "Robotics"];

function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      className={cn(
        "rounded-full border px-3 py-1.5 text-xs font-medium",
        on ? "border-primary bg-primary/10 text-primary" : "text-muted-foreground hover:bg-muted",
      )}
    >
      {children}
    </button>
  );
}

export default function StartupsPage() {
  const qc = useQueryClient();
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [city, setCity] = useState("");
  const [sector, setSector] = useState("");
  const [source, setSource] = useState("");
  const [age, setAge] = useState("2y");
  const [hiringOnly, setHiringOnly] = useState(false);
  const [matchingOnly, setMatchingOnly] = useState(false);
  const [sort, setSort] = useState("relevance");
  const [page, setPage] = useState(1);
  const [careers, setCareers] = useState<Record<number, { busy?: boolean; url?: string | null; found?: boolean }>>({});

  useEffect(() => {
    const t = setTimeout(() => setDebounced(q), 300);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => setPage(1), [debounced, city, sector, source, age, hiringOnly, matchingOnly, sort]);

  const meta = useQuery({ queryKey: ["startups", "meta"], queryFn: () => api<StartupsMeta>("/startups/meta") });
  const list = useQuery({
    queryKey: ["startups", "list", debounced, city, sector, source, age, hiringOnly, matchingOnly, sort, page],
    queryFn: () =>
      api<Page<StartupRow>>("/startups", {
        query: { q: debounced, city, sector, source, age, hiring_only: hiringOnly, matching_only: matchingOnly, sort, page_no: page, page_size: 24 },
      }),
    placeholderData: keepPreviousData,
  });

  const refresh = useMutation({
    mutationFn: () => api<{ found: number; new: number; updated: number; sources: Record<string, string> }>("/startups/refresh", { method: "POST" }),
    onSuccess: (r) => {
      const failed = Object.entries(r.sources).filter(([, v]) => v.startsWith("error"));
      toast.success(r.new ? `Found ${r.new} new startup${r.new === 1 ? "" : "s"}` : "No new startups since the last check", {
        description: failed.length ? `Couldn't reach: ${failed.map(([k]) => k).join(", ")}` : undefined,
      });
      qc.invalidateQueries({ queryKey: ["startups"] });
    },
    onError: (e) => toast.error((e as Error).message),
  });

  // first visit: the list is empty until the sources have been read once
  const autoRan = useRef(false);
  useEffect(() => {
    if (!autoRan.current && meta.data && meta.data.total === 0 && !meta.data.refreshing) {
      autoRan.current = true;
      refresh.mutate();
    }
  }, [meta.data, refresh]);

  const findCareers = async (s: StartupRow) => {
    setCareers((c) => ({ ...c, [s.id]: { busy: true } }));
    try {
      const r = await api<{ careers_url: string | null; found: boolean; ats: string | null }>(`/startups/${s.id}/careers`, { method: "POST" });
      setCareers((c) => ({ ...c, [s.id]: { url: r.careers_url, found: r.found } }));
      if (r.found) toast.success(`Found ${s.name}'s careers page`, { description: "Its openings will be included in your next job search (RUN)." });
      else toast.info(`No public careers page found for ${s.name}`, { description: "Try their website or LinkedIn page instead." });
    } catch (e) {
      setCareers((c) => ({ ...c, [s.id]: {} }));
      toast.error((e as Error).message);
    }
  };

  const m = meta.data;
  const d = list.data;
  const busy = refresh.isPending || !!m?.refreshing;

  return (
    <div>
      <PageHeader
        title="New startups in India"
        description="Young Indian startups from Y Combinator's directory and this week's startup funding news. A startup that just raised money is usually about to hire."
        actions={
          <Button onClick={() => refresh.mutate()} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" /> : <RefreshCw />}
            {busy ? "Checking sources…" : "Find new startups"}
          </Button>
        }
      />

      <p className="-mt-2 mb-4 text-xs text-muted-foreground">
        {m ? `${m.total} startups tracked` : "Loading…"}
        {m?.last_refreshed_at && ` · updated ${timeAgo(m.last_refreshed_at)}`} · refreshed automatically once a day · sources: Y Combinator, Inc42, YourStory, Entrackr, ET Tech
      </p>

      <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-center">
        <div className="relative flex-1">
          <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input className="h-10 pl-9" placeholder="Search name, product or sector…" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <NativeSelect className="h-10 lg:w-44" value={city} onChange={(e) => setCity(e.target.value)} aria-label="City">
          <option value="">All cities</option>
          {m?.cities.map((c) => (
            <option key={c.name} value={c.name}>
              {c.name} ({c.count})
            </option>
          ))}
        </NativeSelect>
        <NativeSelect className="h-10 lg:w-40" value={age} onChange={(e) => setAge(e.target.value)} aria-label="Founded or funded">
          {AGES.map(([v, l]) => (
            <option key={v} value={v}>
              {l}
            </option>
          ))}
        </NativeSelect>
        <NativeSelect className="h-10 lg:w-44" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort">
          <option value="relevance">Best fit for my resume</option>
          <option value="newest">Newest first</option>
          <option value="funding">Recently funded</option>
          <option value="name">Name A–Z</option>
        </NativeSelect>
      </div>

      <div className="mb-5 flex flex-wrap items-center gap-1.5">
        <Chip on={matchingOnly} onClick={() => setMatchingOnly(!matchingOnly)}>
          <Sparkles className="mr-1 inline h-3 w-3" />
          Matches my skills
        </Chip>
        <Chip on={hiringOnly} onClick={() => setHiringOnly(!hiringOnly)}>
          Hiring now
        </Chip>
        <Chip on={source === "yc"} onClick={() => setSource(source === "yc" ? "" : "yc")}>
          Y Combinator
        </Chip>
        <Chip on={source === "news"} onClick={() => setSource(source === "news" ? "" : "news")}>
          Recently funded
        </Chip>
        <span className="mx-1 h-5 w-px bg-border" />
        {SECTORS.map((s) => (
          <Chip key={s} on={sector === s} onClick={() => setSector(sector === s ? "" : s)}>
            {s}
          </Chip>
        ))}
      </div>

      {list.isLoading || (busy && !d?.items.length) ? (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-56" />
          ))}
        </div>
      ) : d && d.items.length ? (
        <>
          <p className="mb-2 text-sm text-muted-foreground">{d.total} startups</p>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {d.items.map((s) => {
              const cs = careers[s.id] ?? {};
              const careersUrl = safeHref(cs.url ?? s.careers_url);
              return (
                <Card key={s.id} className="flex flex-col p-4">
                  <div className="flex items-start gap-3">
                    <CompanyAvatar name={s.name} logo={s.logo_url} />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <p className="truncate font-semibold">{s.name}</p>
                        {s.is_hiring && <Badge variant="success">Hiring</Badge>}
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
                        {s.city && (
                          <span className="inline-flex items-center gap-1">
                            <MapPin className="h-3 w-3" />
                            {s.city}
                          </span>
                        )}
                        {s.team_size && (
                          <span className="inline-flex items-center gap-1">
                            <Users className="h-3 w-3" />~{s.team_size} people
                          </span>
                        )}
                        {s.batch && <span>YC {s.batch}</span>}
                      </div>
                    </div>
                  </div>

                  {(s.one_liner || s.description) && <p className="mt-3 line-clamp-3 text-sm">{s.one_liner || s.description}</p>}

                  {s.funding_date && (
                    <div className="mt-3 rounded-lg bg-muted/60 p-2.5 text-xs">
                      <div className="flex items-center gap-1.5 font-medium">
                        <BadgeIndianRupee className="h-3.5 w-3.5 text-success" />
                        Raised {s.funding_amount ?? "funding"}
                        {s.funding_round && ` · ${s.funding_round}`}
                        <span className="font-normal text-muted-foreground">· {fmtDate(s.funding_date)}</span>
                      </div>
                      {s.news_title && safeHref(s.news_url) && (
                        <a href={safeHref(s.news_url)} target="_blank" rel="noopener noreferrer nofollow" className="mt-1 line-clamp-2 text-muted-foreground hover:underline">
                          <Newspaper className="mr-1 inline h-3 w-3" />
                          {s.news_title}
                        </a>
                      )}
                    </div>
                  )}

                  <div className="mt-3 flex flex-wrap gap-1">
                    {s.sector && <Badge variant="outline">{s.sector}</Badge>}
                    {s.tags
                      .filter((t) => t !== s.sector)
                      .slice(0, 4)
                      .map((t) => (
                        <Badge key={t} variant="muted">
                          {t}
                        </Badge>
                      ))}
                  </div>

                  {s.matched.length > 0 && (
                    <p className="mt-2 text-xs text-primary">
                      <Sparkles className="mr-1 inline h-3 w-3" />
                      Fits your resume: {s.matched.join(", ")}
                    </p>
                  )}

                  <div className="mt-auto flex flex-wrap items-center gap-2 pt-3">
                    {s.open_jobs_count > 0 && s.company_id && (
                      <Button asChild size="sm">
                        <Link href={`/jobs?company=${s.company_id}`}>{s.open_jobs_count} jobs</Link>
                      </Button>
                    )}
                    {careersUrl ? (
                      <Button asChild size="sm" variant="outline">
                        <a href={careersUrl} target="_blank" rel="noopener noreferrer nofollow">
                          Careers <ExternalLink />
                        </a>
                      </Button>
                    ) : (
                      <Button size="sm" variant="outline" disabled={cs.busy || cs.found === false} onClick={() => findCareers(s)}>
                        {cs.busy ? <Loader2 className="animate-spin" /> : <Search />}
                        {cs.found === false ? "No careers page" : "Find careers page"}
                      </Button>
                    )}
                    {safeHref(s.website) && (
                      <Button asChild size="sm" variant="ghost">
                        <a href={safeHref(s.website)} target="_blank" rel="noopener noreferrer nofollow">
                          Website <ExternalLink />
                        </a>
                      </Button>
                    )}
                    {safeHref(s.profile_url) && (
                      <Button asChild size="sm" variant="ghost">
                        <a href={safeHref(s.profile_url)} target="_blank" rel="noopener noreferrer nofollow">
                          YC profile <ExternalLink />
                        </a>
                      </Button>
                    )}
                  </div>
                </Card>
              );
            })}
          </div>
          <div className="mt-4 flex items-center justify-between">
            <span className="text-sm text-muted-foreground">
              Page {d.page} of {Math.max(1, d.pages)}
            </span>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                <ChevronLeft /> Prev
              </Button>
              <Button variant="outline" size="sm" disabled={page >= d.pages} onClick={() => setPage(page + 1)}>
                Next <ChevronRight />
              </Button>
            </div>
          </div>
        </>
      ) : list.isError ? (
        <EmptyState
          icon={Rocket}
          title="Couldn't load startups"
          description="If you just updated the app, restart the backend server so it picks up the new code, then reload this page."
        />
      ) : (
        <EmptyState
          icon={Rocket}
          title={m?.total ? "No startups match these filters" : "No startups yet"}
          description={m?.total ? "Try a longer time range, another city, or clear the filters." : "Press “Find new startups” to read the sources."}
        />
      )}
    </div>
  );
}
