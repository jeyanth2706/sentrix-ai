'use client';

/**
 * Billing.
 *
 * Two meters, not one: a site fee plus a per-AI-channel fee. Only 20–35% of
 * cameras at a typical site need intelligence, and charging for all of them
 * at Western per-camera rates is what kills Indian conversion. The screen
 * makes that split explicit so the customer can see exactly what drives the
 * number — and what would change it.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, formatIndian, formatRupees } from '@/lib/api';

interface Plan {
  code: string;
  name: string;
  description?: string;
  site_fee_rupees: number;
  included_channels: number;
  included_ai: number;
  ai_channel_rupees: number;
  extra_channel_rupees: number;
  annual_discount_pct: number;
}

interface Usage {
  channels_connected: number;
  channels_ai: number;
  storage_gb: number;
  nl_searches: number;
  copilot_msgs: number;
  estimated_cost_rupees: number;
}

interface GST {
  taxable_rupees: number;
  gst_rate: number;
  is_interstate: boolean;
  cgst_rupees: number;
  sgst_rupees: number;
  igst_rupees: number;
  total_tax_rupees: number;
  place_of_supply: string;
  supplier_state: string;
  explanation: string;
}

interface Invoice {
  id: string;
  invoice_number: string;
  issue_date: string;
  total_rupees: number;
  balance_rupees: number;
  status: string;
  is_interstate: boolean;
}

export default function BillingPage() {
  const qc = useQueryClient();
  const plans = useQuery({ queryKey: ['plans'], queryFn: api.billing.plans });
  const usage = useQuery({ queryKey: ['usage'], queryFn: api.billing.usage });
  const gst = useQuery({ queryKey: ['estimate'], queryFn: api.billing.estimate });
  const invoices = useQuery({ queryKey: ['invoices'], queryFn: api.billing.invoices });
  const subs = useQuery({ queryKey: ['subs'], queryFn: api.billing.subscription });

  const generate = useMutation({
    mutationFn: api.billing.generateInvoice,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['invoices'] }),
  });

  const u = usage.data as unknown as Usage | undefined;
  const g = gst.data as unknown as GST | undefined;
  const planList = (plans.data ?? []) as unknown as Plan[];
  const invoiceList = (invoices.data ?? []) as unknown as Invoice[];
  const activePlan = (subs.data?.[0] as { plan_code?: string } | undefined)?.plan_code;

  return (
    <main className="mx-auto max-w-6xl space-y-6 p-6">
      <header>
        <h1 className="text-2xl font-semibold">Billing</h1>
        <p className="text-sm text-fg-muted">
          Gridvane AI Solutions · GSTIN-compliant invoicing in INR
        </p>
      </header>

      {u && (
        <section className="card p-6">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">
            This period
          </h2>
          <div className="mt-4 grid gap-4 sm:grid-cols-4">
            <Meter
              label="Connected cameras"
              value={formatIndian(u.channels_connected)}
              note="Live view, health and recording checks. Priced per site."
            />
            <Meter
              label="AI channels"
              value={formatIndian(u.channels_ai)}
              note="Only the cameras running a skill. This is the meter that moves."
              accent
            />
            <Meter label="Cloud storage" value={`${u.storage_gb.toFixed(1)} GB`} />
            <Meter
              label="Estimated"
              value={formatRupees(u.estimated_cost_rupees)}
              note="Before tax"
            />
          </div>
          {u.channels_connected > 0 && (
            <p className="mt-4 text-xs text-fg-muted">
              {((u.channels_ai / u.channels_connected) * 100).toFixed(0)}% of your
              cameras have AI enabled. Most sites settle between 20% and 35% —
              entrance, till, strong room, loading bay.
            </p>
          )}
        </section>
      )}

      {g && (
        <section className="card p-6">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">
            Tax breakdown
          </h2>
          <dl className="mt-4 space-y-2 text-sm">
            <Row label="Taxable value" value={formatRupees(g.taxable_rupees)} />
            {g.is_interstate ? (
              <Row
                label={`IGST @ ${g.gst_rate}%`}
                value={formatRupees(g.igst_rupees)}
              />
            ) : (
              <>
                <Row
                  label={`CGST @ ${g.gst_rate / 2}%`}
                  value={formatRupees(g.cgst_rupees)}
                />
                <Row
                  label={`SGST @ ${g.gst_rate / 2}%`}
                  value={formatRupees(g.sgst_rupees)}
                />
              </>
            )}
            <div className="border-t border-white/10 pt-2">
              <Row
                label="Total payable"
                value={formatRupees(g.taxable_rupees + g.total_tax_rupees)}
                bold
              />
            </div>
          </dl>
          <p className="mt-3 text-xs text-fg-muted">{g.explanation}</p>
        </section>
      )}

      <section>
        <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-fg-muted">
          Plans
        </h2>
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
          {planList.map((p) => (
            <article
              key={p.code}
              className={`card p-5 ${p.code === activePlan ? 'ring-1 ring-brand' : ''}`}
            >
              <div className="flex items-baseline justify-between">
                <h3 className="font-medium">{p.name}</h3>
                {p.code === activePlan && (
                  <span className="rounded bg-brand/20 px-2 py-0.5 text-[10px] text-brand">
                    CURRENT
                  </span>
                )}
              </div>
              <p className="mt-2 text-2xl font-semibold tabular-nums">
                {p.site_fee_rupees === 0 ? 'Free' : formatRupees(p.site_fee_rupees)}
                {p.site_fee_rupees > 0 && (
                  <span className="text-sm font-normal text-fg-muted">/site/mo</span>
                )}
              </p>
              {p.ai_channel_rupees > 0 && (
                <p className="mt-1 text-sm text-state-ai">
                  + {formatRupees(p.ai_channel_rupees)} per AI channel
                </p>
              )}
              <ul className="mt-4 space-y-1 text-xs text-fg-secondary">
                <li>{formatIndian(p.included_channels)} cameras included</li>
                <li>{p.included_ai} AI channels included</li>
                {p.extra_channel_rupees > 0 && (
                  <li>{formatRupees(p.extra_channel_rupees)} per extra camera</li>
                )}
                {p.annual_discount_pct > 0 && (
                  <li className="text-state-ok">
                    {p.annual_discount_pct.toFixed(0)}% off annually
                  </li>
                )}
              </ul>
              {p.description && (
                <p className="mt-3 text-xs text-fg-muted">{p.description}</p>
              )}
            </article>
          ))}
        </div>
      </section>

      <section className="card p-6">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-fg-muted">
            Invoices
          </h2>
          <button
            className="btn-ghost"
            disabled={generate.isPending}
            onClick={() => generate.mutate()}
          >
            {generate.isPending ? 'Generating…' : 'Generate current period'}
          </button>
        </div>

        {invoiceList.length === 0 ? (
          <p className="mt-4 text-sm text-fg-muted">No invoices yet.</p>
        ) : (
          <table className="mt-4 w-full text-sm">
            <thead className="text-left text-xs uppercase text-fg-muted">
              <tr className="border-b border-white/5">
                <th className="py-2">Number</th>
                <th className="py-2">Date</th>
                <th className="py-2">Supply</th>
                <th className="py-2 text-right">Total</th>
                <th className="py-2 text-right">Balance</th>
                <th className="py-2">Status</th>
              </tr>
            </thead>
            <tbody>
              {invoiceList.map((inv) => (
                <tr key={inv.id} className="border-b border-white/5 last:border-0">
                  <td className="py-2 font-mono text-xs">{inv.invoice_number}</td>
                  <td className="py-2 text-fg-secondary">{inv.issue_date}</td>
                  <td className="py-2 text-xs text-fg-muted">
                    {inv.is_interstate ? 'Inter-state (IGST)' : 'Intra-state (CGST+SGST)'}
                  </td>
                  <td className="py-2 text-right tabular-nums">
                    {formatRupees(inv.total_rupees)}
                  </td>
                  <td className="py-2 text-right tabular-nums">
                    {formatRupees(inv.balance_rupees)}
                  </td>
                  <td className="py-2">
                    <span
                      className={`rounded px-2 py-0.5 text-xs ${
                        inv.status === 'paid'
                          ? 'bg-state-ok/20 text-state-ok'
                          : 'bg-state-warn/20 text-state-warn'
                      }`}
                    >
                      {inv.status}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {/* Stated plainly because it is a commitment, not a setting. */}
      <p className="rounded-md border border-white/10 p-4 text-xs text-fg-muted">
        If a payment fails we degrade features after a grace period — AI analytics
        and cloud upload pause. We never delete your footage and never stop your
        local recording.
      </p>
    </main>
  );
}

function Meter({
  label, value, note, accent,
}: { label: string; value: string; note?: string; accent?: boolean }) {
  return (
    <div>
      <p className="text-xs uppercase tracking-wide text-fg-muted">{label}</p>
      <p
        className={`mt-1 text-2xl font-semibold tabular-nums ${
          accent ? 'text-state-ai' : ''
        }`}
      >
        {value}
      </p>
      {note && <p className="mt-1 text-xs text-fg-muted">{note}</p>}
    </div>
  );
}

function Row({ label, value, bold }: { label: string; value: string; bold?: boolean }) {
  return (
    <div className="flex justify-between">
      <dt className={bold ? 'font-medium' : 'text-fg-secondary'}>{label}</dt>
      <dd className={`tabular-nums ${bold ? 'font-semibold' : ''}`}>{value}</dd>
    </div>
  );
}
