import { useCallback } from "react";
import { useTranslation } from "react-i18next";

import { useApiClient } from "@/app/ApiClientProvider";
import { useReadResource } from "@/app/reads/useReadResource";
import type { AgentCampaignResult } from "@generated/models";

/** Mount on either the selected Run or the campaign page, never both. */
export function useAgentCampaign(campaignId: string) {
  const client = useApiClient();
  const { t } = useTranslation();
  const request = useCallback(
    (signal: AbortSignal) => client.agentCampaign(campaignId, { signal }),
    [client, campaignId],
  );
  return useReadResource<AgentCampaignResult>({
    scope: "agent-campaign", source: "Campaign readback", identity: campaignId || null,
    enabled: Boolean(campaignId), errorMessage: t("gameTape.campaign.loadFailed"), request,
    pollIntervalMs: 5000,
    shouldPoll: ({ operator }) => operator?.state === "running" || operator?.state === "paused" || operator?.state === "cancel_requested"
      || (operator?.state === "disabled" && operator.active_run_id !== null),
    validate: (value) => {
      if (value.campaign_id !== campaignId
        || (value.intent && value.intent.campaign_id !== campaignId)
        || value.decision_history.some(({ fact }) => fact.campaign_id !== campaignId)
        || value.operator?.controls?.some((receipt) => receipt.campaign_id !== campaignId)) {
        throw new Error("Campaign result identity mismatch");
      }
    },
  });
}
