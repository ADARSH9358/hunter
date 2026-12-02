"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, BellOff, CheckCheck, ChevronDown, ChevronRight, ExternalLink, Loader2, Mail, MailWarning, Send, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { EmptyState, PageHeader } from "@/components/common";
import { JobDetailSheet } from "@/components/jobs";
import { Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle, Input, Label, NativeSelect, Skeleton, Switch } from "@/components/ui";
import { api } from "@/lib/api";
import type { AlertSettings, JobAlert, JobAlertDetail, Page } from "@/lib/types";
import { cn, fmtDate, safeHref, timeAgo } from "@/lib/utils";

type AlertPage = Page<JobAlert> & { unread: number };
type Form = Pick<AlertSettings, "recipient_email" | "min_score" | "max_jobs_per_email" | "max_posted_age_days" | "check_every_hours" | "sender_account_id">;

const intervalLabel = (h: number) => (h === 0 ? "Only after searches I start" : h === 1 ? "Every hour" : h === 24 ? "Once a day" : `Every ${h} hours`);
const scoreVariant = (s: number) => (s >= 75 ? "success" : s >= 60 ? "default" : s >= 40 ? "warning" : "muted") as "success" | "default" | "warning" | "muted";

export default function AlertsPage() {
  const qc = useQueryClient();
  const [page, setPage] = useState(1);
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [openJob, setOpenJob] = useState<number | null>(null);
  const settings = useQuery({ queryKey: ["alerts", "settings"], queryFn: () => api<AlertSettings>("/alerts/settings") });
  const list = useQuery({
    queryKey: ["alerts", "list", page, unreadOnly],
    queryFn: () => api<AlertPage>("/alerts", { query: { page_no: page, page_size: 20, unread_only: unreadOnly } }),
    refetchInterval: 30000,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["alerts"] });

  const readAll = useMutation({
    mutationFn: () => api<{ marked: number }>("/alerts/read-all", { method: "POST" }),
    onSuccess: refresh,
  });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Job alerts"
        description="Every time a search finds new jobs that match your resume, an alert is saved here. Each job only ever appears in one alert."
        actions={
          list.data && list.data.unread > 0 ? (
            <Button variant="outline" size="sm" onClick={() => readAll.mutate()} disabled={readAll.isPending}>
              <CheckCheck /> Mark all as read
            </Button>
          ) : undefined
        }
      />

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-3 lg:col-span-2">
          <div className="flex items-center gap-2 text-sm">
            <button onClick={() => { setUnreadOnly(false); setPage(1); }} className={cn("rounded-full px-3 py-1", !unreadOnly ? "bg-accent text-accent-foreground font-medium" : "text-muted-foreground hover:bg-muted")}>
              All {list.data && !unreadOnly ? `(${list.data.total})` : ""}
            </button>
            <button onClick={() => { setUnreadOnly(true); setPage(1); }} className={cn("rounded-full px-3 py-1", unreadOnly ? "bg-accent text-accent-foreground font-medium" : "text-muted-foreground hover:bg-muted")}>
              Unread {list.data ? `(${list.data.unread})` : ""}
            </button>
          </div>

          {list.isLoading ? (
            <Skeleton className="h-64" />
          ) : list.data && list.data.items.length ? (
            <>
              {list.data.items.map((a) => (
                <AlertItem key={a.id} alert={a} canEmail={!!settings.data?.can_send} onOpenJob={setOpenJob} onChanged={refresh} />
              ))}
              {list.data.pages > 1 && (
                <div className="flex items-center justify-end gap-2 pt-2">
                  <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                    Previous
                  </Button>
                  <span className="text-xs text-muted-foreground">
                    Page {page} of {list.data.pages}
                  </span>
                  <Button size="sm" variant="outline" disabled={page >= list.data.pages} onClick={() => setPage(page + 1)}>
                    Next
                  </Button>
                </div>
              )}
            </>
          ) : (
            <EmptyState
              icon={Bell}
              title={unreadOnly ? "No unread alerts" : "No job alerts yet"}
              description={
                settings.data?.enabled === false
                  ? "Job alerts are turned off. Switch them on in the panel on the right."
                  : "When a search finds new jobs that match your resume, they show up here. Your very first search only sets the baseline."
              }
            />
          )}
        </div>

        <div className="lg:col-span-1">{settings.data ? <SettingsPanel s={settings.data} /> : <Skeleton className="h-96" />}</div>
      </div>

      <JobDetailSheet jobId={openJob} onClose={() => setOpenJob(null)} />
    </div>
  );
}

/* ----------------------------------------------------------------- one alert */
function AlertItem({ alert: a, canEmail, onOpenJob, onChanged }: { alert: JobAlert; canEmail: boolean; onOpenJob: (id: number) => void; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const detail = useQuery({ queryKey: ["alerts", "detail", a.id], queryFn: () => api<JobAlertDetail>(`/alerts/${a.id}`), enabled: open });
  const markRead = useMutation({
    mutationFn: (read: boolean) => api(`/alerts/${a.id}/read`, { method: "POST", query: { read } }),
    onSuccess: onChanged,
  });
  const remove = useMutation({
    mutationFn: () => api(`/alerts/${a.id}`, { method: "DELETE" }),
    onSuccess: () => {
      toast.success("Alert deleted");
      onChanged();
    },
  });
  const email = useMutation({
    mutationFn: () => api<JobAlert>(`/alerts/${a.id}/email`, { method: "POST" }),
    onSuccess: (r) => {
      if (r.email_status === "sent") toast.success(`Alert emailed to ${r.recipient_email}`);
      else toast.error(r.error_message ?? "The email could not be sent");
      onChanged();
    },
    onError: (e) => toast.error((e as Error).message),
  });

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && !a.is_read) markRead.mutate(true);
  };

  return (
    <Card className={cn("overflow-hidden", !a.is_read && "border-primary/40 bg-primary/[0.03]")}>
      <div className="flex flex-wrap items-center gap-3 p-4">
        <button onClick={toggle} className="flex min-w-0 flex-1 items-start gap-3 text-left" aria-expanded={open}>
          {open ? <ChevronDown className="mt-0.5 h-4 w-4 shrink-0" /> : <ChevronRight className="mt-0.5 h-4 w-4 shrink-0" />}
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              {!a.is_read && <span className="h-2 w-2 rounded-full bg-primary" aria-label="Unread" />}
              <span className={cn("truncate text-sm", !a.is_read ? "font-semibold" : "font-medium")}>{a.title || `${a.job_count} new jobs`}</span>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span title={fmtDate(a.created_at)}>{timeAgo(a.created_at)}</span>
              <span>·</span>
              <span>
                {a.job_count} job{a.job_count === 1 ? "" : "s"}
              </span>
              {a.email_status === "sent" && (
                <Badge variant="success">
                  <Mail /> Emailed
                </Badge>
              )}
              {a.email_status === "failed" && <Badge variant="destructive">Email failed</Badge>}
              {a.email_status === "sending" && <Badge variant="default">Sending email…</Badge>}
            </div>
            {a.email_status === "failed" && a.error_message && <p className="mt-1 text-xs text-destructive">{a.error_message}</p>}
          </div>
        </button>
        <div className="flex items-center gap-1">
          {(a.email_status === null || a.email_status === "failed") && canEmail && (
            <Button size="sm" variant="ghost" onClick={() => email.mutate()} disabled={email.isPending} title={a.email_status === "failed" ? "Retry the email" : "Email this alert to me"}>
              {email.isPending ? <Loader2 className="animate-spin" /> : <Send />} {a.email_status === "failed" ? "Retry" : "Email"}
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => markRead.mutate(!a.is_read)} title={a.is_read ? "Mark as unread" : "Mark as read"}>
            <CheckCheck className={a.is_read ? "text-muted-foreground" : ""} />
          </Button>
          <Button size="sm" variant="ghost" onClick={() => remove.mutate()} disabled={remove.isPending} aria-label="Delete alert">
            <Trash2 />
          </Button>
        </div>
      </div>

      {open && (
        <div className="border-t bg-card">
          {detail.isLoading ? (
            <Skeleton className="m-4 h-24" />
          ) : detail.data && detail.data.jobs.length ? (
            <ul className="divide-y">
              {detail.data.jobs.map((j) => {
                const href = safeHref(j.apply_url);
                return (
                  <li key={j.job_id} className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
                    <Badge variant={scoreVariant(j.score)} className="tabular-nums">
                      {j.score}%
                    </Badge>
                    <button onClick={() => onOpenJob(j.job_id)} className="min-w-0 flex-1 text-left">
                      <p className="truncate font-medium hover:underline">{j.title}</p>
                      <p className="truncate text-xs text-muted-foreground">
                        {[j.company_name, j.location || (j.work_mode === "remote" ? "Remote" : null), j.experience_text, j.salary_text].filter(Boolean).join(" · ")}
                      </p>
                    </button>
                    {j.status !== "active" && <Badge variant="muted">No longer listed</Badge>}
                    {href && j.status === "active" && (
                      <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-primary hover:underline">
                        Apply <ExternalLink className="h-3 w-3" />
                      </a>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="p-4 text-sm text-muted-foreground">The jobs in this alert are no longer available.</p>
          )}
        </div>
      )}
    </Card>
  );
}

/* ----------------------------------------------------------------- settings */
function SettingsPanel({ s }: { s: AlertSettings }) {
  const qc = useQueryClient();
  const [form, setForm] = useState<Form>({
    recipient_email: s.recipient_email,
    min_score: s.min_score,
    max_jobs_per_email: s.max_jobs_per_email,
    max_posted_age_days: s.max_posted_age_days,
    check_every_hours: s.check_every_hours,
    sender_account_id: s.sender_account_id,
  });
  useEffect(() => {
    setForm((f) => ({ ...f, check_every_hours: s.check_every_hours, min_score: s.min_score }));
  }, [s.check_every_hours, s.min_score]);

  const save = useMutation({
    mutationFn: (patch: Partial<AlertSettings>) => api<AlertSettings>("/alerts/settings", { method: "PUT", body: JSON.stringify(patch) }),
    onSuccess: (d, patch) => {
      qc.setQueryData(["alerts", "settings"], d);
      const keys = Object.keys(patch);
      if (keys.length === 1 && keys[0] === "enabled") toast.success(d.enabled ? "Job alerts turned on" : "Job alerts turned off");
      else if (keys.length === 1 && keys[0] === "email_enabled") toast.success(d.email_enabled ? `Alerts will also be emailed to ${d.effective_recipient}` : "Alert emails turned off");
      else toast.success("Alert settings saved");
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const test = useMutation({
    mutationFn: () => api<{ sent_to: string; channel: string }>("/alerts/test", { method: "POST" }),
    onSuccess: (d) => toast.success(`Test email sent to ${d.sent_to} via ${d.channel === "gmail" ? "Gmail" : "SMTP"}`),
    onError: (e) => toast.error((e as Error).message),
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          {s.enabled ? <Bell className="h-4 w-4 text-primary" /> : <BellOff className="h-4 w-4 text-muted-foreground" />} Alert settings
        </CardTitle>
        <CardDescription>Only jobs that are new to you, still open and at or above your minimum match score create an alert.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-5 text-sm">
        <div className="flex items-center justify-between gap-3">
          <Label htmlFor="alerts-on" className="text-sm">
            Save new-job alerts
          </Label>
          <Switch id="alerts-on" checked={s.enabled} disabled={save.isPending} onCheckedChange={(v) => save.mutate({ enabled: v })} />
        </div>

        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate(form);
          }}
        >
          <Field label="Check for new jobs" hint={s.scheduler_enabled ? (s.enabled && s.next_check_at && s.check_every_hours ? `Next automatic search ${fmtDate(s.next_check_at)}` : undefined) : "Automatic searches are disabled on the server (ALERT_SCHEDULER_ENABLED)."}>
            <NativeSelect value={form.check_every_hours} onChange={(e) => setForm({ ...form, check_every_hours: Number(e.target.value) })}>
              {s.check_intervals.map((h) => (
                <option key={h} value={h}>
                  {intervalLabel(h)}
                </option>
              ))}
            </NativeSelect>
          </Field>
          <Field label={`Minimum match score: ${form.min_score}%`}>
            <input
              type="range"
              min={0}
              max={100}
              step={5}
              value={form.min_score}
              onChange={(e) => setForm({ ...form, min_score: Number(e.target.value) })}
              className="w-full accent-primary"
              aria-label="Minimum match score"
            />
          </Field>
          <Field label="Skip postings older than (days)" hint="Only applies when the posting date is known.">
            <Input type="number" min={1} max={90} value={form.max_posted_age_days} onChange={(e) => setForm({ ...form, max_posted_age_days: Number(e.target.value) })} />
          </Field>

          <div className="space-y-4 rounded-lg border p-3">
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor="email-on" className="flex items-center gap-2 text-sm">
                <Mail className="h-4 w-4" /> Also email me each alert
              </Label>
              <Switch id="email-on" checked={s.email_enabled} disabled={save.isPending} onCheckedChange={(v) => save.mutate({ email_enabled: v })} />
            </div>
            {s.email_enabled && !s.can_send && (
              <p className="flex gap-2 text-xs text-amber-600">
                <MailWarning className="h-4 w-4 shrink-0" />
                <span>
                  Alerts are still saved here, but can&apos;t be emailed yet: connect Gmail in{" "}
                  <Link href="/applications" className="underline">
                    Applications → Settings
                  </Link>{" "}
                  or set SMTP_* in the backend .env.
                </span>
              </p>
            )}
            {s.email_enabled && (
              <>
                <Field label="Email address" hint="Leave empty to use your login email.">
                  <Input type="email" placeholder={s.effective_recipient} value={form.recipient_email} onChange={(e) => setForm({ ...form, recipient_email: e.target.value })} />
                </Field>
                <Field label="Jobs listed per email">
                  <Input type="number" min={1} max={50} value={form.max_jobs_per_email} onChange={(e) => setForm({ ...form, max_jobs_per_email: Number(e.target.value) })} />
                </Field>
                {s.gmail_accounts.length > 1 && (
                  <Field label="Send from Gmail account">
                    <NativeSelect value={form.sender_account_id ?? ""} onChange={(e) => setForm({ ...form, sender_account_id: e.target.value ? Number(e.target.value) : null })}>
                      <option value="">First connected account</option>
                      {s.gmail_accounts.map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.email}
                        </option>
                      ))}
                    </NativeSelect>
                  </Field>
                )}
                <Button type="button" variant="outline" size="sm" onClick={() => test.mutate()} disabled={test.isPending || !s.can_send}>
                  {test.isPending ? <Loader2 className="animate-spin" /> : <Send />} Send test email
                </Button>
              </>
            )}
          </div>

          <Button type="submit" size="sm" disabled={save.isPending}>
            {save.isPending && <Loader2 className="animate-spin" />} Save settings
          </Button>
        </form>
        <p className="text-xs text-muted-foreground">Last search: {s.last_search_at ? timeAgo(s.last_search_at) : "never"}.</p>
      </CardContent>
    </Card>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <Label className="text-xs">{label}</Label>
      {children}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}
