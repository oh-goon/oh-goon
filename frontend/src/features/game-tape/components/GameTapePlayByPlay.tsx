import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { StatusBadge } from "@/components/common/StatusBadge";
import { GameTapeStatus } from "@generated/enums";
import type { GameTape, GameTapeEvent } from "@generated/models";
import { formatTime, statusSymbol, statusTone } from "@/features/game-tape/gameTapeFormat";

const PLAY_BY_PLAY_PAGE_SIZE = 50;
const FAILURE_STATUSES: ReadonlySet<string> = new Set([
  GameTapeStatus.FAILED,
  GameTapeStatus.INTERRUPTED,
  GameTapeStatus.ATTENTION_REQUIRED,
]);

export function GameTapePlayByPlay({
  tape,
  onSelect,
}: {
  tape: GameTape;
  onSelect(id: string): void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const events = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const all = tape.play_by_play ?? [];
    if (!needle) return all;
    return all.filter((event) =>
      [event.event_type, event.message, event.step_id, event.repository_name, event.status]
        .filter(Boolean)
        .join(" ")
        .toLowerCase()
        .includes(needle),
    );
  }, [query, tape.play_by_play]);
  const pageCount = Math.max(1, Math.ceil(events.length / PLAY_BY_PLAY_PAGE_SIZE));
  const boundedPage = Math.min(page, pageCount - 1);
  useEffect(() => {
    if (page !== boundedPage) setPage(boundedPage);
  }, [boundedPage, page]);
  useEffect(() => setPage(0), [query]);
  const start = boundedPage * PLAY_BY_PLAY_PAGE_SIZE;
  const visible = events.slice(start, start + PLAY_BY_PLAY_PAGE_SIZE);
  return (
    <div className="game-tape-play-by-play">
      <details className="advanced-disclosure game-tape-ledger-contract">
        <summary>{t("gameTape.playByPlay.contractTitle")}</summary>
        <span>{t("gameTape.playByPlay.contract")}</span>
      </details>
      <label className="game-tape-search">
        <span>{t("gameTape.playByPlay.search")}</span>
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.currentTarget.value)}
          aria-label={t("gameTape.playByPlay.search")}
        />
      </label>
      <p role="status">
        {t("gameTape.playByPlay.showing", {
          from: events.length ? start + 1 : 0,
          to: Math.min(start + visible.length, events.length),
          total: events.length,
          all: (tape.play_by_play ?? []).length,
        })}
      </p>
      <ol>
        {visible.map((event) => (
          <li key={event.event_id}>
            <EventRow event={event} onSelect={onSelect} />
          </li>
        ))}
      </ol>
      {events.length === 0 ? <p className="muted">{t("gameTape.playByPlay.noMatches")}</p> : null}
      {pageCount > 1 ? (
        <nav className="button-row" aria-label={t("gameTape.playByPlay.pagination")}>
          <button
            className="button button--secondary button--compact"
            type="button"
            disabled={boundedPage === 0}
            onClick={() => setPage(Math.max(0, boundedPage - 1))}
          >
            {t("common.previous")}
          </button>
          <span>
            {t("gameTape.playByPlay.page", { page: boundedPage + 1, total: pageCount })}
          </span>
          <button
            className="button button--secondary button--compact"
            type="button"
            disabled={boundedPage + 1 >= pageCount}
            onClick={() => setPage(Math.min(pageCount - 1, boundedPage + 1))}
          >
            {t("common.next")}
          </button>
        </nav>
      ) : null}
    </div>
  );
}

function EventRow({ event, onSelect }: { event: GameTapeEvent; onSelect(id: string): void }) {
  const { t } = useTranslation();
  const isFailure = event.status !== null && event.status !== undefined && FAILURE_STATUSES.has(event.status);
  const body = (
    <>
      <span className="game-tape-event__time">{formatTime(event.occurred_at)}</span>
      <span className="game-tape-event__sequence">#{event.sequence}</span>
      <span className="game-tape-event__body">
        <strong>{t(`gameTape.events.${event.event_type}`, { defaultValue: event.event_type })}</strong>
        <small>{eventContext(event)}</small>
        <span>{event.message}</span>
      </span>
      {event.status ? (
        <span className="button-row">
          <b className="game-tape-status-mark" data-status={event.status} aria-hidden="true">
            {statusSymbol(event.status)}
          </b>
          <StatusBadge label={t(`gameTape.status.${event.status}`)} tone={statusTone(event.status)} />
        </span>
      ) : null}
    </>
  );
  const className = [
    "game-tape-event",
    event.step_execution_id ? "game-tape-event--selectable" : null,
    isFailure ? "game-tape-event--failure" : null,
  ]
    .filter(Boolean)
    .join(" ");
  if (!event.step_execution_id) return <div className={className} data-status={event.status ?? undefined}>{body}</div>;
  return (
    <button className={className} type="button" data-status={event.status ?? undefined} onClick={() => onSelect(event.step_execution_id ?? "")}>
      {body}
    </button>
  );
}

function eventContext(event: GameTapeEvent): string {
  return [event.repository_name, event.step_id ? `${event.step_order ?? "?"}. ${event.step_id}` : null]
    .filter(Boolean)
    .join(" · ");
}
