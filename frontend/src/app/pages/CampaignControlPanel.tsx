import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useApiClient, useMutationBusy, usePresentationLocationAuthority, useReportMutationFeedback } from "@/app/ApiClientProvider";
import { canonicalIdentity } from "@/domain/identity/canonicalValue";
import type { AgentCampaignControlRequest, AgentCampaignControlReceipt, AgentCampaignIntent, AgentCampaignOperator } from "@generated/models";

type Action = AgentCampaignControlRequest["action"];
type Submission = {
  request: AgentCampaignControlRequest;
  observation: AgentCampaignOperator;
  status: "pending" | "recorded" | "unknown" | "stale";
};

function matchesRequest(receipt: AgentCampaignControlReceipt, request: AgentCampaignControlRequest, id: string) {
  return receipt.campaign_id === id && receipt.request_id === request.request_id
    && receipt.expected_revision === request.expected_revision && receipt.revision > request.expected_revision
    && receipt.action === request.action && receipt.authority_token === request.authority_token;
}

export function CampaignControlPanel({ intent, operator, fresh }: {
  intent: AgentCampaignIntent;
  operator: AgentCampaignOperator;
  fresh: boolean;
}) {
  const { t } = useTranslation();
  const client = useApiClient();
  const busy = useMutationBusy();
  const reportMutation = useReportMutationFeedback("fleet-run");
  const location = usePresentationLocationAuthority();
  const [preview, setPreview] = useState<{ action: Action; identity: string } | null>(null);
  const [submission, setSubmission] = useState<Submission | null>(null);
  const submitting = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { if (preview) heading.current?.focus(); }, [preview]);

  // Clock readings change during review. Bind consent to the original limits and actual selection.
  const identity = canonicalIdentity({
    intent, revision: operator.revision, token: operator.authority_token, active: operator.active_run_id,
    provider: operator.current_provider, state: operator.state, runs: operator.remaining_runs,
    goal: operator.goal_sha256, summary: operator.goal_summary,
  });
  const actions = operator.authority_token ? operator.allowed_actions : [];
  const expired = preview && (preview.identity !== identity || !actions.includes(preview.action));
  const recorded = submission && (submission.status === "recorded" ||
    operator.controls.some((receipt) => matchesRequest(receipt, submission.request, intent.campaign_id)));
  const blocked = !fresh || busy || submission?.status === "pending"
    || Boolean(submission && (operator === submission.observation || operator.revision < submission.request.expected_revision
      || (recorded && operator.revision === submission.request.expected_revision)));
  // Only another explicit confirmation after a fresh read can repeat an unacknowledged request.
  const replay = submission?.status === "unknown" && !recorded
    && operator.revision === submission.request.expected_revision
    && operator.authority_token === submission.request.authority_token ? submission.request : null;

  const submit = async () => {
    if (!preview || expired || blocked || submitting.current || !operator.authority_token) return;
    const owner = location.capture();
    const request: AgentCampaignControlRequest = {
      action: preview.action, authority_token: operator.authority_token,
      expected_revision: operator.revision,
      request_id: replay?.action === preview.action ? replay.request_id : globalThis.crypto.randomUUID(),
    };
    submitting.current = true;
    setPreview(null);
    setSubmission({ request, observation: operator, status: "pending" });
    try {
      const result = await client.controlAgentCampaign(intent.campaign_id, request);
      reportMutation(result);
      if (!location.owns(owner)) return;
      const status = result.outcome === "saved" && matchesRequest(result.value, request, intent.campaign_id)
        ? "recorded" : result.outcome === "stale" ? "stale" : "unknown";
      setSubmission({ request, observation: operator, status });
    } catch {
      if (location.owns(owner)) setSubmission({ request, observation: operator, status: "unknown" });
    } finally {
      submitting.current = false;
    }
  };

  return <section className="campaign-controls" aria-label={t("campaignControls.title")}>
    <h3>{t("campaignControls.title")}</h3>
    {submission ? <p role="status">{recorded
      ? t(`campaignControls.recorded.${submission.request.action}`)
      : t(`campaignControls.submission.${submission.status}`)} <code>{submission.request.request_id}</code></p> : null}
    {preview ? <div className="campaign-controls__preview">
      <h4 tabIndex={-1} ref={heading}>{t(`campaignControls.review.${preview.action}`)}</h4>
      {expired ? <p role="alert">{t("campaignControls.expired")}</p> : <>
        <p>{t(`campaignControls.effect.${preview.action}`)}</p>
        {replay?.action === preview.action ? <p>{t("campaignControls.replay")} <code>{replay.request_id}</code></p> : null}
        <dl className="campaign-status__facts">
          <div><dt>{t("gameTape.campaign.identity")}</dt><dd><code>{intent.campaign_id}</code> · {t("gameTape.campaign.revision", { revision: operator.revision })}</dd></div>
          <div><dt>{t("campaignOperator.activeRun")}</dt><dd>{operator.active_run_id ?? t("campaignOperator.noneActive")}</dd></div>
          <div><dt>{t("gameTape.campaign.repository")}</dt><dd><code>{intent.repository_id}</code></dd></div>
          <div><dt>{t("campaignControls.writeRoots")}</dt><dd><code>{intent.write_roots?.join(", ") || "—"}</code></dd></div>
          <div><dt>{t("gameTape.campaign.execution")}</dt><dd><code>{intent.original_execution_digest}</code></dd></div>
          <div><dt>{t("gameTape.campaign.scope")}</dt><dd><code>{intent.scope_identity ?? "—"}</code></dd></div>
          <div className="campaign-status__wide"><dt>{t("campaignOperator.goal")}</dt>
            <dd>{operator.goal_summary ?? t("campaignOperator.unknown")}</dd>
            {operator.goal_sha256 ? <dd><code>{operator.goal_sha256}</code></dd> : null}
          </div>
          <div><dt>{t("gameTape.campaign.initialSteps")}</dt><dd>{intent.initial_step_ids.join(", ")}</dd></div>
          {intent.goal ? <>
            <div><dt>{t("campaignOperator.regression")}</dt><dd>{intent.goal.regression.map(({ step_id }) => step_id).join(", ")}</dd></div>
            <div><dt>{t("campaignOperator.verification")}</dt><dd>{intent.goal.verification.map(({ step_id }) => step_id).join(", ")}</dd></div>
            <div><dt>{t("campaignControls.stallLimits")}</dt><dd>{t("campaignControls.stallRule", {
              attempts: intent.goal.policy.max_stalled_attempts, seconds: intent.goal.policy.max_seconds_without_progress,
            })}</dd></div>
          </> : null}
          <div><dt>{t("campaignOperator.provider")}</dt><dd>{operator.current_provider ?? t("campaignOperator.unknown")}</dd></div>
          {intent.provider_labels?.length ? <div><dt>{t("campaignControls.providers")}</dt><dd>{intent.provider_labels.join(" → ")}</dd></div> : null}
          <div><dt>{t("gameTape.campaign.deadline")}</dt><dd>{intent.deadline_at}</dd></div>
          <div><dt>{t("gameTape.campaign.remainingRuns")}</dt><dd>{operator.remaining_runs} / {intent.maximum_runs}</dd></div>
          <div><dt>{t("campaignOperator.remainingTime")}</dt><dd>{t("campaignOperator.seconds", { value: Math.floor(operator.remaining_seconds) })} / {t("campaignOperator.seconds", { value: intent.budget.timeout_seconds })}</dd></div>
          <div><dt>{t("campaignControls.attempts")}</dt><dd>{intent.budget.max_attempts}</dd></div>
          <div><dt>{t("campaignControls.stepTimeout")}</dt><dd>{t("campaignOperator.seconds", { value: intent.budget.step_timeout_seconds })}</dd></div>
        </dl>
        <p>{t("campaignControls.limits")}</p>
      </>}
      <div className="button-row">
        <button type="button" className="button button--secondary" onClick={() => setPreview(null)}>{t("campaignControls.back")}</button>
        {!expired ? <button type="button" className={preview.action === "cancel" ? "button button--danger" : "button button--primary"}
          disabled={blocked} onClick={() => { void submit(); }}>{t(`campaignControls.confirm.${preview.action}`)}</button> : null}
      </div>
    </div> : actions.length ? <div className="button-row">
      {actions.map((action) => <button key={action} type="button" className="button button--secondary"
        disabled={blocked} onClick={() => setPreview({ action, identity })}>{t(`campaignControls.review.${action}`)}</button>)}
    </div> : <p>{t("campaignControls.none")}</p>}
    {operator.controls.length ? <details className="advanced-disclosure">
      <summary>{t("campaignControls.receipts")}</summary>
      <ol>{operator.controls.map((receipt) => <li key={receipt.request_id}>
        {t(`campaignControls.recorded.${receipt.action}`)} {t("gameTape.campaign.revision", { revision: receipt.revision })} · {receipt.recorded_at}
        <br /><code>{receipt.request_id}</code>{receipt.active_run_id ? <> · <code>{receipt.active_run_id}</code></> : null}
      </li>)}</ol>
    </details> : null}
  </section>;
}
