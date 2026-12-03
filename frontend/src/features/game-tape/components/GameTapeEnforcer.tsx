import { useTranslation } from "react-i18next";

import type { GameTape as GameTapeModel } from "@generated/models";
import { useApiClient } from "@/app/ApiClientProvider";
import { DownloadButton } from "@/components/common/DownloadButton";

export function GameTapeEnforcer({ tape }: { tape: GameTapeModel }) {
  const { t } = useTranslation();
  const client = useApiClient();
  return <section className="game-tape-enforcer" aria-label={t("gameTape.enforcer.title")}>
    <header><div><span className="eyebrow">{t("gameTape.enforcer.eyebrow")}</span><h3>{t("gameTape.enforcer.title")}</h3></div></header>
    <p>{t("gameTape.enforcer.contract")}</p>
    {tape.enforcer_receipt_available ? <DownloadButton
      filename={`${tape.fleet_run_id}-enforcer.yml`}
      load={() => client.downloadEnforcerReceipt(tape.fleet_run_id)}
    >{t("gameTape.enforcer.download")}</DownloadButton> : <p className="muted">{t("gameTape.enforcer.unavailable")}</p>}
  </section>;
}
