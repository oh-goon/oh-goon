import { useTranslation } from "react-i18next";

import { StatusBadge } from "@/components/common/StatusBadge";
import { useAgentCampaign } from "@/features/game-tape/hooks/useAgentCampaign";
import type { AgentCampaignOperator } from "@generated/models";

/** Present the operator's separate read cut without attaching control handlers to Game Tape. */
export function GameTapeCampaignStatus({ campaignId, campaignHref }: { campaignId: string; campaignHref: string }) {
  const { t } = useTranslation();
  const { resource } = useAgentCampaign(campaignId);
  return <div className="campaign-observation">
    <a className="button button--secondary" href={campaignHref}>{t("campaignOperator.openOriginal")}</a>
    {resource.failure ? <p role="alert">{t("gameTape.campaign.loadFailed")}</p> : null}
    {resource.status === "read-loading" ? <p role="status">{t("gameTape.campaign.loading")}</p> : null}
    {resource.data?.operator ? <CampaignStatus operator={resource.data.operator} /> : null}
  </div>;
}

export function CampaignStatus({ operator, activeRunHref }: { operator: AgentCampaignOperator; activeRunHref?: string }) {
  const { t, i18n } = useTranslation();
  const unknown = t("campaignOperator.unknown");
  const number = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 3 });
  const seconds = (value: number | null) => value === null ? unknown : t("campaignOperator.seconds", { value: number.format(value) });
  const active = operator.active_run_id;
  return <section className="campaign-status" aria-label={t("campaignOperator.title")}>
    <header>
      <div>
        <span className="eyebrow">{t("gameTape.campaign.revision", { revision: operator.revision })}</span>
        <h3>{t("campaignOperator.title")}</h3>
      </div>
      <StatusBadge label={t(`campaignOperator.states.${operator.state}`)} />
    </header>
    <dl className="campaign-status__facts">
      <div className="campaign-status__wide">
        <dt>{t("campaignOperator.goal")}</dt>
        <dd>{operator.goal_summary ?? unknown}</dd>
        {operator.goal_sha256 ? <dd><code>{operator.goal_sha256}</code></dd> : null}
      </div>
      <div><dt>{t("campaignOperator.activeRun")}</dt><dd>{active
        ? activeRunHref ? <a href={activeRunHref}>{active}</a> : <code>{active}</code>
        : t("campaignOperator.noneActive")}</dd></div>
      <div><dt>{t("campaignOperator.cleanup")}</dt><dd>{t(`campaignOperator.cleanupStates.${operator.cleanup}`)}</dd></div>
      <div><dt>{t("campaignOperator.provider")}</dt><dd>{operator.current_provider ?? unknown}</dd></div>
      <div><dt>{t("campaignOperator.switch")}</dt><dd>{operator.switch_reason
        ? t(`campaignOperator.switches.${operator.switch_reason}`, { defaultValue: operator.switch_reason })
        : t("campaignOperator.noSwitch")}</dd></div>
      <div><dt>{t("gameTape.campaign.remainingRuns")}</dt><dd>{operator.remaining_runs}</dd></div>
      <div><dt>{t("campaignOperator.remainingTime")}</dt><dd>{seconds(operator.remaining_seconds)}</dd></div>
      <div><dt>{t("campaignOperator.milestone")}</dt><dd>{operator.last_milestone ?? unknown}</dd></div>
      <div><dt>{t("campaignOperator.lastGainAge")}</dt><dd>{seconds(operator.last_gain_age_seconds)}</dd></div>
      <div className="campaign-status__wide"><dt>{t("campaignOperator.finalCandidate")}</dt><dd><code>{operator.final_candidate ?? unknown}</code></dd></div>
    </dl>
    <dl className="campaign-status__times">
      {(["elapsed_seconds", "active_seconds", "waiting_seconds", "unknown_seconds"] as const).map((field) =>
        <div key={field}><dt>{t(`campaignOperator.timing.${field}`)}</dt><dd>{seconds(operator[field])}</dd></div>
      )}
    </dl>
    <p className="muted">{t("campaignOperator.durationRule")}</p>
    <p className="campaign-status__next"><strong>{t("campaignOperator.nextAction")}</strong> {t(`campaignOperator.next.${operator.next_safe_action}`, { defaultValue: operator.next_safe_action })}</p>
  </section>;
}
