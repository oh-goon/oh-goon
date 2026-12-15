import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import { useApiClient } from "@/app/ApiClientProvider";
import { useReadResource } from "@/app/reads/useReadResource";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { canonicalIdentity } from "@/domain/identity/canonicalValue";
import type { CatalogNavigationProfile, CatalogNavigationProfileRequest, CatalogSearchHit, IncludedFleetRepository } from "@generated/models";

export interface CatalogNavigationInspection {
  request: CatalogNavigationProfileRequest;
  sourceHit?: CatalogSearchHit;
}

interface Props {
  repository: IncludedFleetRepository;
  selection: CatalogNavigationInspection | null;
  disabled: boolean;
  onInspect: (path: string, limit: number) => void;
  onClear: () => void;
}

const discardOnError = () => false;

export function CatalogNavigationProfilePanel({ repository, selection, disabled, onInspect, onClear }: Props) {
  const { t } = useTranslation();
  const client = useApiClient();
  const [path, setPath] = useState("");
  const [limit, setLimit] = useState(8);
  const repositoryId = repository.repository.repository_id;
  const request = useCallback((signal: AbortSignal) => {
    if (!selection) return Promise.reject(new Error("Select a navigation profile before inspection"));
    return client.catalogNavigationProfile(repositoryId, selection.request, { signal });
  }, [client, repositoryId, selection]);
  const profileRead = useReadResource<CatalogNavigationProfile>({
    scope: "catalog-navigation-profile",
    source: "catalog navigation profile",
    identity: selection && canonicalIdentity({ repositoryId, selection }),
    enabled: selection !== null,
    request,
    errorMessage: t("catalog.navigation.failed"),
    retainDataOnError: discardOnError,
    validate: (value) => {
      if (!selection || value.repository.repository_id !== repositoryId || value.repository_instance_id !== repository.repository_instance_id) throw new Error("Navigation profile belongs to another repository selection");
      const selected = selection.request;
      if (selected.expected_source_authority_id && value.source_authority.authority_id !== selected.expected_source_authority_id) throw new Error("Navigation profile belongs to another source capture");
      const expectedPath = selected.targets ? null : selected.path ?? ".";
      const expectedLimit = selected.targets?.length ?? selected.limit ?? 8;
      if (value.selection.path !== expectedPath || value.selection.limit !== expectedLimit) throw new Error("Navigation profile does not match the selected area and limit");
      if (selected.targets) {
        if (canonicalIdentity(selected.targets) !== canonicalIdentity(value.targets.map((target) => target.target))) throw new Error("Navigation profile does not match the selected symbols");
        const hit = selection.sourceHit;
        const target = hit && value.targets.find((entry) => entry.target === `${hit.path}::${hit.qualname}`);
        if (hit && (!target || target.first_line !== hit.first_line || target.last_line !== hit.last_line)) throw new Error("Navigation profile does not match the displayed symbol occurrence");
      }
    },
  });
  const loading = profileRead.resource.status === "read-loading" || profileRead.resource.status === "read-refreshing";
  const profile = profileRead.resource.status === "read-fresh" ? profileRead.resource.data : null;
  return <section className="panel catalog-navigation" aria-busy={loading} aria-labelledby="catalog-navigation-title">
    <div className="section-heading"><div><span className="eyebrow">{t("catalog.stages.explore")}</span><h2 id="catalog-navigation-title">{t("catalog.navigation.title")}</h2><p>{t("catalog.navigation.help")}</p></div></div>
    <div className="form-grid">
      <label><span>{t("catalog.navigation.path")}</span><input value={path} disabled={disabled} onChange={(event) => { onClear(); setPath(event.target.value); }} placeholder={t("catalog.navigation.pathPlaceholder")} /></label>
      <label><span>{t("catalog.navigation.limit")}</span><select value={limit} disabled={disabled} onChange={(event) => { onClear(); setLimit(Number(event.target.value)); }}>{[1, 4, 8, 16].map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
    </div>
    <button className="button button--secondary" type="button" disabled={disabled || loading} onClick={() => { profileRead.clear(); onInspect(path, limit); }}>{loading ? t("catalog.navigation.loading") : t("catalog.navigation.inspect")}</button>
    {loading ? <p role="status">{t("catalog.navigation.loading")}</p> : null}
    {profileRead.resource.status === "read-error" ? <ErrorBanner message={profileRead.resource.failure?.message ?? t("catalog.navigation.failed")} /> : null}
    {profile ? <NavigationEvidence profile={profile} /> : selection === null ? <p className="muted">{t("catalog.navigation.empty")}</p> : null}
  </section>;
}

function NavigationEvidence({ profile }: { profile: CatalogNavigationProfile }) {
  const { t } = useTranslation();
  const notReported = t("catalog.navigation.notReported");
  return <div className="catalog-evidence">
    <h3>{t("catalog.navigation.results")}</h3>
    <p role="status">{t("catalog.navigation.selection", { selected: profile.selection.selected_count, eligible: profile.selection.eligible_count, omitted: profile.selection.omitted_count })}</p>
    <p className="notice notice--scope">{t("catalog.navigation.scopeHelp")}</p>
    <dl className="catalog-facts">
      <div><dt>{t("catalog.navigation.area")}</dt><dd>{profile.selection.path ?? t("catalog.navigation.exactSelection")}</dd></div>
      <div><dt>{t("catalog.navigation.basis")}</dt><dd>{profile.selection.basis}</dd></div>
      <div><dt>{t("catalog.navigation.limit")}</dt><dd>{profile.selection.limit}</dd></div>
      {Object.entries(profile.summary).map(([key, value]) => <div key={key}><dt>{t(`catalog.navigation.metrics.${key}`)}</dt><dd>{value}</dd></div>)}
      <div><dt>{t("catalog.navigation.coverage")}</dt><dd>{profile.coverage == null ? notReported : JSON.stringify(profile.coverage, null, 2)}</dd></div>
      <div><dt>{t("catalog.negativeEvidence")}</dt><dd>{profile.negative_evidence_admissible ? t("catalog.navigation.admissible") : t("catalog.navigation.notAdmissible")}</dd></div>
    </dl>
    <h4>{t("catalog.navigation.targets")}</h4>
    {profile.targets.length === 0 ? <p>{t("catalog.navigation.noTargets")}</p> : <ol className="catalog-hit-list catalog-navigation-targets">{profile.targets.map((target) => <li key={`${target.source_identity}:${target.target}`}>
      <h5><code>{target.target}</code></h5>
      <p>{t("catalog.navigation.lines", { first: target.first_line, last: target.last_line, count: target.span_lines })}</p>
      <dl className="catalog-facts">
        <div><dt>{t("catalog.navigation.language")}</dt><dd>{target.language ?? notReported}</dd></div>
        <div><dt>{t("catalog.navigation.callAnalysis")}</dt><dd>{target.call_analysis ?? notReported}</dd></div>
        <div><dt>{t("catalog.navigation.verifierReasons")}</dt><dd>{notReported}</dd></div>
      </dl>
      <details><summary>{t("catalog.navigation.dimensions")}</summary><dl className="catalog-facts">{Object.entries(target.dimensions).map(([key, value]) => <div key={key}><dt>{t(`catalog.navigation.metrics.${key}`)}</dt><dd>{value}</dd></div>)}</dl></details>
      <h6>{t("catalog.navigation.verificationPaths")}</h6>
      {target.verification_paths.length > 0 ? <ul className="compact-list">{target.verification_paths.map((path) => <li key={path}><code>{path}</code></li>)}</ul> : <p>{t("catalog.navigation.noVerificationPaths")}</p>}
      <p>{t("catalog.navigation.verificationOmitted", { count: target.verification_paths_omitted })}</p>
      <details><summary>{t("catalog.navigation.targetEvidence")}</summary><dl className="catalog-facts"><div><dt>{t("catalog.navigation.sourceIdentity")}</dt><dd><code>{target.source_identity}</code></dd></div><div><dt>{t("catalog.navigation.targetCoverage")}</dt><dd><pre className="catalog-yaml">{JSON.stringify(target.coverage, null, 2)}</pre></dd></div></dl></details>
    </li>)}</ol>}
    <details><summary>{t("catalog.navigation.provenance")}</summary>
      <dl className="catalog-facts">
        <div><dt>{t("catalog.navigation.sourceAuthority")}</dt><dd><code>{profile.source_authority.authority_id}</code></dd></div>
        <div><dt>{t("catalog.navigation.producer")}</dt><dd><code>{profile.producer_identity}</code></dd></div>
        <div><dt>{t("catalog.navigation.executionEffect")}</dt><dd>{profile.execution_effect}</dd></div>
      </dl>
      <h4>{t("catalog.freshness")}</h4><pre className="catalog-yaml">{JSON.stringify(profile.freshness, null, 2)}</pre>
      <h4>{t("catalog.navigation.bounds")}</h4><pre className="catalog-yaml">{JSON.stringify(profile.bounds, null, 2)}</pre>
      <h4>{t("catalog.navigation.nativeEvidence")}</h4><pre className="catalog-yaml">{JSON.stringify(profile.technical_evidence, null, 2)}</pre>
    </details>
  </div>;
}
