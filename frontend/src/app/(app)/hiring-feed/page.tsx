"use client";

import { useEffect, useRef, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle, Check, ChevronLeft, ChevronRight, Copy, EyeOff, ExternalLink, Flame, Linkedin, Loader2, Mail, MapPin, RefreshCw,
  Search, Settings2, Sparkles, Undo2, UserPlus, Users,
} from "lucide-react";
import { toast } from "sonner";
import { CompanyAvatar, EmptyState, PageHeader, TagInput } from "@/components/common";
import { Badge, Button, Card, Input, Label, NativeSelect, Skeleton, Switch, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui";
import { api } from "@/lib/api";
import type { HiringFeedSettings, HiringFeedStatus, HiringPostRow, HiringRecruiter, Page } from "@/lib/types";
import { cn, safeHref, timeAgo } from "@/lib/utils";

const SEEN_KEY = "jobhunt.hiringFeed.lastSeenId";

function readSeen(): number {
  try {
    return Number(window.localStorage.getItem(SEEN_KEY) || 0);
  } catch {
    return 0;
  }
}

function writeSeen(id: number) {
  try {
    window.localStorage.setItem(SEEN_KEY, String(id));
  } catch {
    /* private mode – "New" badges just won't persist */
  }
}

function firstName(name: string | null) {
  return (name || "").trim().split(/\s+/)[0] || "there";
}

/** A short LinkedIn connection note (LinkedIn allows 300 characters). */
function connectionNote(p: { author: { name: string | null }; title: string; company: string | null }, me?: string) {
  const role = p.title.startsWith("Hiring post") ? "the opening you posted" : `the ${p.title} opening`;
  const at = p.company && p.company !== "Not specified" ? ` at ${p.company}` : "";
  const note = `Hi ${firstName(p.author.name)}, I saw your post about ${role}${at}. My background matches it well and I'd love to be considered. Could we connect so I can share my resume?${me ? ` – ${me}` : ""}`;
  return note.slice(0, 300);
}

function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      className={cn("rounded-full border px-3 py-1.5 text-xs font-medium", on ? "border-primary bg-primary/10 text-primary" : "text-muted-foreground hover:bg-muted")}
    >
      {children}
    </button>
  );
}

function Countdown({ to }: { to: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  if (!to) return null;
  const s = Math.max(0, Math.round((new Date(to).getTime() - now) / 1000));
  return <span className="tabular-nums">{s === 0 ? "now" : `in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`}</span>;
}

export default function HiringFeedPage() {
  const qc = useQueryClient();
  const [tab, setTab] = useState("posts");
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [show, setShow] = useState("active");
  const [frequentOnly, setFrequentOnly] = useState(false);
  const [withEmail, setWithEmail] = useState(false);
  const [matchingOnly, setMatchingOnly] = useState(false);
  const [page, setPage] = useState(1);
  const [days, setDays] = useState("30");
  const [showSettings, setShowSettings] = useState(false);
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const [seen, setSeen] = useState(0);

  useEffect(() => setSeen(readSeen()), []);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(q), 300);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => setPage(1), [debounced, show, frequentOnly, withEmail, matchingOnly]);

  const me = useQuery({ queryKey: ["me"], queryFn: () => api<{ email: string; full_name?: string }>("/auth/me") });
  const status = useQuery({
    queryKey: ["hiring-feed", "status"],
    queryFn: () => api<HiringFeedStatus>("/hiring-feed/status"),
    refetchInterval: 10000,
  });
  const st = status.data;
  const live = !!st?.settings.enabled;

  const posts = useQuery({
    queryKey: ["hiring-feed", "posts", debounced, show, frequentOnly, withEmail, matchingOnly, page],
    queryFn: () =>
      api<Page<HiringPostRow>>("/hiring-feed", {
        query: { q: debounced, show, frequent_only: frequentOnly, with_email: withEmail, matching_only: matchingOnly, page_no: page, page_size: 30 },
      }),
    placeholderData: keepPreviousData,
    refetchInterval: live ? 15000 : false,
  });
  const recruiters = useQuery({
    queryKey: ["hiring-feed", "recruiters", days],
    queryFn: () => api<{ items: HiringRecruiter[]; total: number }>("/hiring-feed/recruiters", { query: { days } }),
    enabled: tab === "people",
    refetchInterval: live ? 30000 : false,
  });

  // toast when the background feed brings in new posts
  const lastTotal = useRef<number | null>(null);
  useEffect(() => {
    const total = st?.posts_total;
    if (total === undefined) return;
    if (lastTotal.current !== null && total > lastTotal.current) {
      const n = total - lastTotal.current;
      toast.success(`${n} new hiring post${n === 1 ? "" : "s"}`);
      qc.invalidateQueries({ queryKey: ["hiring-feed", "posts"] });
      qc.invalidateQueries({ queryKey: ["hiring-feed", "recruiters"] });
    }
    lastTotal.current = total;
  }, [st?.posts_total, qc]);

  // posts newer than the last visit are marked "New"; remember them as seen after a few seconds
  const maxId = posts.data?.items.reduce((m, p) => Math.max(m, p.id), 0) ?? 0;
  useEffect(() => {
    if (!maxId || maxId <= readSeen()) return;
    const t = setTimeout(() => writeSeen(maxId), 5000);
    return () => clearTimeout(t);
  }, [maxId]);

  const save = useMutation({
    mutationFn: (patch: Partial<HiringFeedSettings>) => api<HiringFeedSettings>("/hiring-feed/settings", { method: "PUT", body: JSON.stringify(patch) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["hiring-feed", "status"] }),
    onError: (e) => toast.error((e as Error).message),
  });
  const fetchNow = useMutation({
    mutationFn: () => api<{ query: string; fetched: number; kept: number; new_posts: number }>("/hiring-feed/fetch", { method: "POST" }),
    onSuccess: (r) => {
      toast.success(r.new_posts ? `${r.new_posts} new hiring post${r.new_posts === 1 ? "" : "s"}` : "No new hiring posts this time", {
        description: `“${r.query}” · ${r.fetched} posts checked, ${r.kept} were India hiring posts`,
      });
      qc.invalidateQueries({ queryKey: ["hiring-feed"] });
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const setAuthor = useMutation({
    mutationFn: (b: { author_key: string; status: "contacted" | "hidden" | null }) =>
      api("/hiring-feed/authors/status", { method: "PUT", body: JSON.stringify(b) }),
    onSuccess: (_, b) => {
      if (b.status === "hidden") toast("Hidden from your feed", { description: "Find them under “Hidden”." });
      qc.invalidateQueries({ queryKey: ["hiring-feed", "posts"] });
      qc.invalidateQueries({ queryKey: ["hiring-feed", "recruiters"] });
    },
    onError: (e) => toast.error((e as Error).message),
  });

  const copyNote = async (p: HiringPostRow) => {
    try {
      await navigator.clipboard.writeText(connectionNote(p, me.data?.full_name));
      toast.success("Connection note copied", { description: "Open their profile → Connect → Add a note → paste." });
    } catch {
      toast.error("Couldn't copy to the clipboard");
    }
  };

  const busy = fetchNow.isPending || !!st?.fetching;
  const d = posts.data;
  const perDay = st ? Math.round((24 * 60) / st.settings.interval_minutes) * st.settings.posts_per_fetch : 0;

  return (
    <div>
      <PageHeader
        title="Hiring on LinkedIn"
        description="Recruiters and hiring managers in India posting “we're hiring” on LinkedIn, collected every few minutes. Connect with them directly while the post is fresh."
        actions={
          <div className="flex items-center gap-2">
            <Button variant="outline" onClick={() => setShowSettings(!showSettings)}>
              <Settings2 /> Settings
            </Button>
            <Button onClick={() => fetchNow.mutate()} disabled={busy || !st?.apify_configured}>
              {busy ? <Loader2 className="animate-spin" /> : <RefreshCw />}
              {busy ? "Fetching…" : "Fetch now"}
            </Button>
          </div>
        }
      />

      {st && !st.apify_configured && (
        <Card className="mb-4 flex items-start gap-3 border-warning/40 bg-warning/5 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
          <div>
            <p className="font-medium">Add your Apify token to use this feed</p>
            <p className="text-muted-foreground">Set APIFY_TOKEN in .env and restart the backend. Posts are read with an Apify actor (about ${st.price_per_post_usd} per post).</p>
          </div>
        </Card>
      )}

      {/* live status bar */}
      <Card className="mb-4 flex flex-col gap-3 p-4 md:flex-row md:items-center">
        <div className="flex items-center gap-3">
          <Switch
            checked={live}
            disabled={!st?.apify_configured || save.isPending}
            onCheckedChange={(v) => save.mutate({ enabled: v })}
            aria-label="Live feed"
          />
          <div>
            <p className="flex items-center gap-2 text-sm font-medium">
              {live ? (
                <>
                  <span className="relative flex h-2 w-2">
                    <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-success opacity-75" />
                    <span className="relative inline-flex h-2 w-2 rounded-full bg-success" />
                  </span>
                  Live
                </>
              ) : (
                "Live feed off"
              )}
            </p>
            <p className="text-xs text-muted-foreground">
              {live && st?.limit_reached
                ? "Paused – daily post limit reached"
                : live && st?.next_fetch_at
                  ? <>Next fetch <Countdown to={st.next_fetch_at} /></>
                  : live && !st?.scheduler_running
                    ? "Scheduler disabled on the server (HIRING_FEED_SCHEDULER_ENABLED)"
                    : "Turn on to fetch new posts automatically"}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2 md:ml-4">
          <Label htmlFor="interval" className="text-xs text-muted-foreground">Every</Label>
          <NativeSelect
            id="interval"
            className="h-9 w-32"
            value={st?.settings.interval_minutes ?? 2}
            onChange={(e) => save.mutate({ interval_minutes: Number(e.target.value) })}
          >
            {(st?.intervals ?? [1, 2, 5, 10, 15, 30, 60]).map((m) => (
              <option key={m} value={m}>
                {m === 60 ? "1 hour" : `${m} min`}
              </option>
            ))}
          </NativeSelect>
        </div>
        {st && (
          <div className="text-xs text-muted-foreground md:ml-auto md:text-right">
            <p>
              <span className="font-medium text-foreground tabular-nums">{st.posts_fetched_24h}</span> / {st.settings.daily_post_limit} posts checked in 24 h · ≈ $
              {st.cost_24h_usd.toFixed(2)}
            </p>
            <p>
              {st.posts_total} saved · {st.last_fetch_at ? `last fetch ${timeAgo(st.last_fetch_at)}` : "never fetched"}
              {st.runs[0]?.error && <span className="text-destructive"> · last fetch failed: {st.runs[0].error}</span>}
            </p>
          </div>
        )}
      </Card>

      {showSettings && st && (
        <Card className="mb-4 space-y-4 p-4">
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <Label htmlFor="ppf">Posts per fetch</Label>
              <Input
                id="ppf"
                type="number"
                min={1}
                max={50}
                defaultValue={st.settings.posts_per_fetch}
                onBlur={(e) => Number(e.target.value) !== st.settings.posts_per_fetch && save.mutate({ posts_per_fetch: Number(e.target.value) })}
              />
              <p className="mt-1 text-xs text-muted-foreground">Newest posts first; after the first fetch only posts newer than the previous fetch are requested.</p>
            </div>
            <div>
              <Label htmlFor="cap">Daily post limit (cost cap)</Label>
              <Input
                id="cap"
                type="number"
                min={10}
                max={st.max_daily_posts}
                defaultValue={st.settings.daily_post_limit}
                onBlur={(e) => Number(e.target.value) !== st.settings.daily_post_limit && save.mutate({ daily_post_limit: Number(e.target.value) })}
              />
              <p className="mt-1 text-xs text-muted-foreground">
                At most ≈ ${(st.settings.daily_post_limit * st.price_per_post_usd).toFixed(2)} a day. Without a cap, every {st.settings.interval_minutes} min ×{" "}
                {st.settings.posts_per_fetch} posts could reach {perDay.toLocaleString()} posts (≈ ${(perDay * st.price_per_post_usd).toFixed(2)}) a day.
              </p>
            </div>
          </div>
          <div>
            <Label>Extra search phrases</Label>
            <TagInput
              value={st.settings.keywords}
              onChange={(v) => save.mutate({ keywords: v })}
              placeholder="e.g. hiring react developer pune – press Enter"
              suggestions={["hiring immediate joiners India", "hiring freshers software engineer India", "we are hiring remote India"]}
            />
            <p className="mt-2 text-xs text-muted-foreground">
              Each fetch uses one phrase, in rotation (built from your resume plus these):{" "}
              {st.queries.map((x) => (
                <Badge key={x} variant="muted" className="mr-1 mt-1">
                  {x}
                </Badge>
              ))}
            </p>
          </div>
        </Card>
      )}

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="mb-4">
          <TabsTrigger value="posts">Latest posts</TabsTrigger>
          <TabsTrigger value="people">
            <Flame className="mr-1 h-3.5 w-3.5" /> Frequent hirers
          </TabsTrigger>
        </TabsList>

        <TabsContent value="posts">
          <div className="mb-3 flex flex-col gap-3 md:flex-row md:items-center">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <Input className="h-10 pl-9" placeholder="Search role, company, person, skill…" value={q} onChange={(e) => setQ(e.target.value)} />
            </div>
            <NativeSelect className="h-10 md:w-44" value={show} onChange={(e) => setShow(e.target.value)} aria-label="Show">
              <option value="active">Feed</option>
              <option value="contacted">Contacted</option>
              <option value="hidden">Hidden</option>
              <option value="all">Everything</option>
            </NativeSelect>
          </div>
          <div className="mb-4 flex flex-wrap gap-1.5">
            <Chip on={frequentOnly} onClick={() => setFrequentOnly(!frequentOnly)}>
              <Flame className="mr-1 inline h-3 w-3" /> Posts often
            </Chip>
            <Chip on={matchingOnly} onClick={() => setMatchingOnly(!matchingOnly)}>
              <Sparkles className="mr-1 inline h-3 w-3" /> Matches my skills
            </Chip>
            <Chip on={withEmail} onClick={() => setWithEmail(!withEmail)}>
              <Mail className="mr-1 inline h-3 w-3" /> Has email
            </Chip>
          </div>

          {posts.isLoading ? (
            <div className="grid gap-3 lg:grid-cols-2">
              {Array.from({ length: 4 }).map((_, i) => (
                <Skeleton key={i} className="h-60" />
              ))}
            </div>
          ) : d && d.items.length ? (
            <>
              <div className="grid gap-3 lg:grid-cols-2">
                {d.items.map((p) => {
                  const profile = safeHref(p.author.url);
                  const isNew = seen > 0 && p.id > seen;
                  const open = expanded[p.id];
                  return (
                    <Card key={p.id} className={cn("flex flex-col p-4", isNew && "ring-1 ring-primary/50")}>
                      <div className="flex items-start gap-3">
                        {p.author.avatar ? (
                          // eslint-disable-next-line @next/next/no-img-element
                          <img src={p.author.avatar} alt="" className="h-10 w-10 shrink-0 rounded-full object-cover" referrerPolicy="no-referrer" />
                        ) : (
                          <CompanyAvatar name={p.author.name || "?"} />
                        )}
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <p className="truncate font-semibold">{p.author.name || "LinkedIn member"}</p>
                            {isNew && <Badge>New</Badge>}
                            {p.author.frequent && (
                              <Badge variant="warning">
                                <Flame className="mr-0.5 h-3 w-3" /> {p.author.posts_30d} posts
                              </Badge>
                            )}
                            {p.author.status === "contacted" && <Badge variant="success">Contacted</Badge>}
                          </div>
                          {p.author.headline && <p className="line-clamp-1 text-xs text-muted-foreground">{p.author.headline}</p>}
                        </div>
                        <span className="shrink-0 text-xs text-muted-foreground">{timeAgo(p.posted_at || p.first_seen_at)}</span>
                      </div>

                      <p className="mt-3 font-medium">{p.title}</p>
                      <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                        {p.company && p.company !== "Not specified" && <span>{p.company}</span>}
                        {p.location && (
                          <span className="inline-flex items-center gap-1">
                            <MapPin className="h-3 w-3" /> {p.location}
                          </span>
                        )}
                      </div>

                      <p className={cn("mt-2 whitespace-pre-line text-sm text-muted-foreground", !open && "line-clamp-4")}>{p.text}</p>
                      {p.text.length > 280 && (
                        <button className="mt-1 self-start text-xs text-primary hover:underline" onClick={() => setExpanded((e) => ({ ...e, [p.id]: !open }))}>
                          {open ? "Show less" : "Show more"}
                        </button>
                      )}

                      {p.matched_skills.length > 0 && (
                        <p className="mt-2 text-xs text-primary">
                          <Sparkles className="mr-1 inline h-3 w-3" /> Fits your resume: {p.matched_skills.join(", ")}
                        </p>
                      )}
                      {p.emails.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-2 text-xs">
                          {p.emails.map((e) => (
                            <a key={e} href={`mailto:${e}`} className="inline-flex items-center gap-1 rounded-md bg-muted px-2 py-1 hover:underline">
                              <Mail className="h-3 w-3" /> {e}
                            </a>
                          ))}
                        </div>
                      )}

                      <div className="mt-auto flex flex-wrap items-center gap-2 pt-3">
                        {profile && (
                          <Button asChild size="sm">
                            <a href={profile} target="_blank" rel="noopener noreferrer nofollow">
                              <UserPlus /> Connect
                            </a>
                          </Button>
                        )}
                        <Button size="sm" variant="outline" onClick={() => copyNote(p)}>
                          <Copy /> Copy note
                        </Button>
                        {safeHref(p.post_url) && (
                          <Button asChild size="sm" variant="ghost">
                            <a href={safeHref(p.post_url)} target="_blank" rel="noopener noreferrer nofollow">
                              <Linkedin /> Post <ExternalLink />
                            </a>
                          </Button>
                        )}
                        <span className="ml-auto flex gap-1">
                          {p.author.status ? (
                            <Button size="sm" variant="ghost" onClick={() => setAuthor.mutate({ author_key: p.author.key, status: null })}>
                              <Undo2 /> Undo
                            </Button>
                          ) : (
                            <>
                              <Button size="sm" variant="ghost" onClick={() => setAuthor.mutate({ author_key: p.author.key, status: "contacted" })}>
                                <Check /> Contacted
                              </Button>
                              <Button size="sm" variant="ghost" aria-label="Hide this person" onClick={() => setAuthor.mutate({ author_key: p.author.key, status: "hidden" })}>
                                <EyeOff />
                              </Button>
                            </>
                          )}
                        </span>
                      </div>
                    </Card>
                  );
                })}
              </div>
              <div className="mt-4 flex items-center justify-between">
                <span className="text-sm text-muted-foreground">
                  {d.total} posts · page {d.page} of {Math.max(1, d.pages)}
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
          ) : posts.isError ? (
            <EmptyState icon={Linkedin} title="Couldn't load the feed" description="Restart the backend so it picks up the new code, then reload this page." />
          ) : (
            <EmptyState
              icon={Linkedin}
              title={st?.posts_total ? "No posts match these filters" : "No hiring posts yet"}
              description={st?.posts_total ? "Clear a filter or switch to “Everything”." : "Turn on the live feed or press “Fetch now”."}
            />
          )}
        </TabsContent>

        <TabsContent value="people">
          <div className="mb-3 flex items-center gap-2">
            <p className="text-sm text-muted-foreground">People and company pages who posted the most India hiring posts in the last</p>
            <NativeSelect className="h-9 w-28" value={days} onChange={(e) => setDays(e.target.value)} aria-label="Window">
              <option value="7">7 days</option>
              <option value="30">30 days</option>
              <option value="90">90 days</option>
            </NativeSelect>
          </div>
          {recruiters.isLoading ? (
            <Skeleton className="h-64" />
          ) : recruiters.data?.items.length ? (
            <div className="space-y-2">
              {recruiters.data.items.map((r) => {
                const profile = safeHref(r.url);
                return (
                  <Card key={r.key} className="flex flex-col gap-3 p-4 md:flex-row md:items-center">
                    <div className="flex min-w-0 flex-1 items-start gap-3">
                      {r.avatar ? (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img src={r.avatar} alt="" className="h-10 w-10 shrink-0 rounded-full object-cover" referrerPolicy="no-referrer" />
                      ) : (
                        <CompanyAvatar name={r.name || "?"} />
                      )}
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <p className="font-semibold">{r.name || "LinkedIn member"}</p>
                          <Badge variant={r.posts >= 2 ? "warning" : "muted"}>
                            {r.posts >= 2 && <Flame className="mr-0.5 h-3 w-3" />}
                            {r.posts} post{r.posts === 1 ? "" : "s"}
                          </Badge>
                          {r.status === "contacted" && <Badge variant="success">Contacted</Badge>}
                        </div>
                        {r.headline && <p className="line-clamp-1 text-xs text-muted-foreground">{r.headline}</p>}
                        <p className="mt-1 line-clamp-1 text-xs">
                          {r.titles.join(" · ")}
                          {r.companies.length > 0 && <span className="text-muted-foreground"> — {r.companies.join(", ")}</span>}
                        </p>
                        <p className="text-xs text-muted-foreground">
                          last post {timeAgo(r.last_post_at)}
                          {r.emails.length > 0 && (
                            <>
                              {" · "}
                              {r.emails.map((e) => (
                                <a key={e} href={`mailto:${e}`} className="mr-2 hover:underline">
                                  {e}
                                </a>
                              ))}
                            </>
                          )}
                        </p>
                      </div>
                    </div>
                    <div className="flex shrink-0 flex-wrap gap-2">
                      {profile && (
                        <Button asChild size="sm">
                          <a href={profile} target="_blank" rel="noopener noreferrer nofollow">
                            <UserPlus /> Connect
                          </a>
                        </Button>
                      )}
                      {safeHref(r.latest_post_url) && (
                        <Button asChild size="sm" variant="outline">
                          <a href={safeHref(r.latest_post_url)} target="_blank" rel="noopener noreferrer nofollow">
                            Latest post <ExternalLink />
                          </a>
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setAuthor.mutate({ author_key: r.key, status: r.status === "contacted" ? null : "contacted" })}
                      >
                        {r.status === "contacted" ? <Undo2 /> : <Check />}
                        {r.status === "contacted" ? "Undo" : "Contacted"}
                      </Button>
                    </div>
                  </Card>
                );
              })}
            </div>
          ) : (
            <EmptyState icon={Users} title="No hiring posts in this window yet" description="People appear here as the feed collects their posts; those who post more than once are marked with a flame." />
          )}
        </TabsContent>
      </Tabs>
    </div>
  );
}
