import { useTranslation } from "react-i18next";

import type {
  AgentCampaignDecision,
  AgentCampaignPhase,
  AgentCampaignResult,
} from "@generated/models";

type DecisionFact = AgentCampaignDecision;
type PhaseFact = AgentCampaignPhase;

function isDecision(fact: AgentCampaignResult["decision_history"][number]["fact"]): fact is DecisionFact {
  return "decision_id" in fact;
}

function isPhase(fact: AgentCampaignResult["decision_history"][number]["fact"]): fact is PhaseFact {
  return "context" in fact && "execution_digest" in fact;
}

/**
 * Strong execution overview projected from typed campaign read facts
 * only. Run success and campaign acceptance are kept distinct: a
 * recorded phase or Run never marks a milestone accepted; only the
 * committed decision history and campaign result do.
 */
export function GameTapeCampaignOverview({ result }: { result: AgentCampaignResult }) {
  const { t } = useTranslation();
  const operator = result.operator ?? null;
  const goal = operator?.goal_summary ?? result.intent?.goal_summary ?? null;
  const phases = result.decision_history
    .map((record) => record.fact)
    .filter(isPhase);
  const decisions = result.decision_history
    .map((record) => record.fact)
    .filter(isDecision);
  const latestDecision = decisions.at(-1) ?? null;
  const latestPhase = phases.at(-1) ?? null;
  const candidates = [
    { label: t("gameTape.campaignOverview.initialCandidate"), value: result.initial_candidate },
    { label: t("gameTape.campaignOverview.lastAdmittedCandidate"), value: result.last_admitted_candidate },
    { label: t("gameTape.campaignOverview.finalCandidate"), value: result.final_candidate },
  ].filter((candidate): candidate is { label: string; value: string } => candidate.value !== null);
  return (
    <section className="campaign-overview" aria-label={t("gameTape.campaignOverview.title")}>
      <header>
        <div>
          <span className="eyebrow">{t("gameTape.campaignOverview.eyebrow")}</span>
          <h2>{t("gameTape.campaignOverview.title")}</h2>
        </div>
        <strong data-result={result.result}>
          {t(`gameTape.campaignOverview.results.${result.result}`)}
        </strong>
      </header>
      <dl className="campaign-overview__facts">
        <div className="campaign-overview__wide">
          <dt>{t("campaignOperator.goal")}</dt>
          <dd>{goal ?? t("campaignOperator.unknown")}</dd>
        </div>
        <div>
          <dt>{t("gameTape.campaignOverview.recordedPhases")}</dt>
          <dd>{phases.length}</dd>
        </div>
        <div>
          <dt>{t("gameTape.campaignOverview.recordedRuns")}</dt>
          <dd>{result.runs.length}</dd>
        </div>
        <div>
          <dt>{t("campaignOperator.provider")}</dt>
          <dd>{operator?.current_provider ?? t("campaignOperator.unknown")}</dd>
        </div>
        <div>
          <dt>{t("gameTape.campaignOverview.currentPhase")}</dt>
          <dd>
            {latestPhase?.context.phase
              ? `${latestPhase.context.phase} · ${t("gameTape.campaignOverview.attempt", { attempt: latestPhase.context.attempt })}`
              : t("campaignOperator.unknown")}
          </dd>
        </div>
        <div>
          <dt>{t("gameTape.campaignOverview.activeRun")}</dt>
          <dd>{operator?.active_run_id ?? t("campaignOperator.noneActive")}</dd>
        </div>
        <div>
          <dt>{t("gameTape.campaignOverview.nextPhase")}</dt>
          <dd>{latestDecision?.next_phase ?? t("campaignOperator.unknown")}</dd>
        </div>
        <div>
          <dt>{t("gameTape.campaignOverview.stopReason")}</dt>
          <dd>{latestDecision?.stop_reason ?? t("campaignOperator.unknown")}</dd>
        </div>
      </dl>
      {candidates.length ? (
        <div className="campaign-overview__candidates">
          <strong>{t("gameTape.campaignOverview.candidates")}</strong>
          <ul>
            {candidates.map((candidate) => (
              <li key={candidate.label}>
                <span>{candidate.label}</span>
                <code>{candidate.value}</code>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {result.incomplete_reasons.length ? (
        <section aria-label={t("gameTape.campaignOverview.blockers")}>
          <strong>{t("gameTape.campaignOverview.blockers")}</strong>
          <ul>
            {result.incomplete_reasons.map((reason, index) => (
              <li key={`${index}:${reason}`}>{reason}</li>
            ))}
          </ul>
        </section>
      ) : null}
      <p className="muted">{t("gameTape.campaignOverview.acceptanceRule")}</p>
    </section>
  );
}
