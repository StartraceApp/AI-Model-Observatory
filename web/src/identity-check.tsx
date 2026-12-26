import { useI18n } from "./i18n";
import type { Row } from "./main";
import type { ModelSummary } from "./reply-match";
import "./identity-check.css";

type Identifier = ModelSummary["models"][number];

function behaviorLead(row: Row): Identifier | undefined {
  // Use a decision that was made without the report. A manually inspected
  // candidate never changes the classifier's leader or the ID comparison.
  const behavior: ModelSummary | undefined = row.behavior_summary;
  if (behavior) {
    return behavior.source === "inferred" ? behavior.models[0] : undefined;
  }
  // Older records can expose a distribution even when the primary summary
  // is the server report. A single reference is not a comparison.
  if (row.model_summary?.source === "inferred")
    return row.model_summary.models[0];
  const shares: Record<string, number> =
    row.reference_match?.candidate_shares ?? {};
  const pairs = Object.entries(shares);
  if (
    pairs.length < 2 ||
    pairs.some(([key, n]) => !key || !Number.isFinite(n) || n < 0 || n > 1) ||
    Math.abs(pairs.reduce((sum, [, n]) => sum + n, 0) - 1) > 0.0001
  )
    return;
  const [name, share] = pairs.sort(
    ([a, x], [b, y]) => y - x || a.localeCompare(b),
  )[0];
  return { name, percent: share * 100, gray: false };
}

function ProbeEvidence({ row }: { row: Row }) {
  const { locale } = useI18n();
  const en = locale === "en";
  const check = row.probe_check;
  if (!check) return null;
  const time = new Date(check.at);
  if (!Number.isFinite(time.getTime())) return null;
  const methods = {
    both: en ? "Numbers + TraceOne" : "数字指纹与 TraceOne",
    digital: en ? "Number test" : "数字指纹",
    traceone: "TraceOne",
    conflict: en ? "Conflicting checks" : "专测结果有分歧",
  };
  const label = check.changed
    ? (en ? "Combined pick" : "综合参考")
    : (en ? "Recent check" : "近期专测");
  const detail = check.kind === "conflict"
    ? (en ? "The checks disagree. The text order is unchanged." : "各项线索不一致，保留文字排名。")
    : check.changed
      ? (en ? `Both checks favor text candidate #${check.rank} in a close match. Percentages still describe this reply only.`
            : `文字候选接近，两项专测都支持第 ${check.rank} 名。百分比仍只看本条文字。`)
      : check.kind === "both"
        ? check.rank === 1
          ? (en ? "Both checks support the text leader. They ran in a separate session." : "两项专测与文字首位一致，来自独立测试会话。")
          : (en ? "Both checks agree, but this reply has no close tie to break." : "两项专测一致，与本条文字首位差距较大，未调整排名。")
        : (en ? "A separate test. One signal alone cannot change the ranking." : "来自单独测试，单项结果不改变本条排名。");
  return (
    <div className="id-probe" data-source={check.kind}>
      <dt>{label}</dt>
      <dd data-warn={check.kind === "conflict"}>
        {check.model && <strong>{check.model}</strong>}
        <span>{methods[check.kind]}</span>
        <time dateTime={check.at} title={time.toLocaleString(locale)}>
          {check.automatic ? (en ? "Retest" : "自动复测") : (en ? "Manual" : "手动体检")}
          {" · "}{time.toLocaleString(locale, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false })}
        </time>
      </dd>
      <dd className="id-detail">{detail}</dd>
    </div>
  );
}

export function IdentityCheck({
  row,
  summary,
  sentLead,
  compact = false,
  pending = false,
}: {
  row: Row;
  summary: ModelSummary;
  sentLead?: Identifier;
  compact?: boolean;
  pending?: boolean;
}) {
  const { t, locale } = useI18n();
  const {
    selected_model: selected,
    configured_model: configured,
    requested_model_slug: request,
  } = row.metadata;
  const requests =
    Array.isArray(row.requested_models) && row.requested_models.length
      ? row.requested_models
      : request
        ? [request]
        : [];
  const reports = summary.source === "reported" ? summary.models : [];
  const server = reports.length === 1 ? reports[0].name : "";
  const body =
    typeof row.response_model === "string" ? row.response_model.trim() : "";
  const fingerprint =
    typeof row.system_fingerprint === "string"
      ? row.system_fingerprint.trim()
      : "";
  const fingerprintConflict = row.fingerprint_conflict === true;
  const hasReceipt =
    row.client === "codex" && (!!body || !!row.response_header_model);
  // An ID in the response body is useful for comparison, but must never
  // change the reported-model list, selected candidate or fingerprint.
  const bodyOnly = !reports.length && !!body;
  const observed = bodyOnly ? body : server;
  const empty = !reports.length && !body;
  const lead = sentLead ?? behaviorLead(row);
  const tentative = sentLead
    ? row.caption_tentative
    : row.behavior_summary?.tentative;
  const gray = new Set(
    [
      ...summary.models,
      ...(sentLead ? [sentLead] : (row.behavior_summary?.models ?? [])),
    ]
      .filter((m: Identifier) => m.gray)
      .map((m: Identifier) => m.name),
  );
  const model = (name: string) => (
    <span>
      {name}
      {gray.has(name) && <span className="match-gray">{t("【灰测】")}</span>}
    </span>
  );
  const base = selected || configured;
  const conflict =
    row.routing_conflict === true || !!(server && body && body !== server);
  function compareIds(): [string, boolean][] {
    const checks: [string, boolean][] = [];
    if (reports.length > 1) checks.push([t("多个报告，无法确定"), true]);
    if (conflict) checks.push([t("响应标识存在冲突"), true]);
    if (reports.length > 1 || (bodyOnly && conflict)) return checks;
    if (!observed) return checks.length ? checks : [[t("无法核对"), false]];

    // Keep agreement on one dimension from hiding a discrepancy on another.
    // With contradictory reports, only show differences from the primary ID.
    function compare(
      expected: string | undefined,
      same: string,
      different: string,
    ) {
      if (!expected) return;
      if (expected !== observed) checks.push([different, true]);
      else if (!conflict) checks.push([same, false]);
    }
    if (requests.length > 1) checks.push([t("本轮有多个请求型号"), false]);
    else compare(requests[0], t("与本轮请求一致"), t("与本轮请求不符"));
    compare(selected, t("与用户选择一致"), t("与用户选择不符"));
    compare(configured, t("与配置一致"), t("与配置不符"));
    return checks.length ? checks : [[t("缺少对照记录"), false]];
  }
  const checks = compareIds();
  return (
    <dl
      className="identity-check"
      data-compact={compact}
      aria-label={t("型号对照")}
    >
      <div>
        <dt>{selected ? t("用户选择") : t("客户端配置")}</dt>
        <dd>{base ? model(base) : t("未记录")}</dd>
        {selected && configured && configured !== selected && (
          <dd className="id-detail">
            {t("客户端配置")} · {model(configured)}
          </dd>
        )}
        {requests.length > 0 && (
          <dd className="id-detail">
            {t("本轮请求")} · {requests.join(" · ")}
          </dd>
        )}
      </div>
      <div>
        <dt>{t("服务端报告")}</dt>
        <dd data-empty={empty}>
          {reports.length
            ? reports.map(({ name }) => <span key={name}>{model(name)}</span>)
            : bodyOnly
              ? model(body)
              : t("未捕获")}
        </dd>
        {bodyOnly ? (
          <dd className="id-detail">
            {t("来源")} · {t("响应体")}
          </dd>
        ) : body ? (
          <dd className="id-detail">
            {t("响应体")} · {model(body)}
          </dd>
        ) : null}
        {fingerprintConflict ? (
          <dd className="id-detail" data-warn="true">
            {t("后端指纹存在冲突")}
          </dd>
        ) : fingerprint ? (
          <dd className="id-detail">
            <details className="id-fingerprint" key={fingerprint}>
              <summary>
                {t("后端指纹")} ·{" "}
                {fingerprint.length > 15
                  ? fingerprint.slice(0, 8) + "…" + fingerprint.slice(-4)
                  : fingerprint}
              </summary>
              <code>{fingerprint}</code>
              <span>{t("服务端返回的配置标识，单独变化不能证明换模。")}</span>
            </details>
          </dd>
        ) : hasReceipt ? (
          <dd className="id-detail">
            {t("未获取到后端指纹，无法直接核对同名变更。")}
          </dd>
        ) : null}
      </div>
      <div>
        <dt>{sentLead ? t("即时指纹") : row.catalog_scope && row.catalog_shares ? t("库内相似度") : t("独立指纹推测")}</dt>
        <dd data-empty={!lead}>
          {lead ? (
            <>
              {model(lead.name)}
              {lead.percent != null && (
                <b>
                  {lead.percent.toLocaleString(locale, {
                    maximumFractionDigits: 1,
                  })}
                  %
                </b>
              )}
            </>
          ) : pending ? (
            "…"
          ) : (
            t("证据不足")
          )}
        </dd>
        {lead && (sentLead ? row.caption_weak : row.behavior_summary?.weak) && (
          <dd className="id-detail">{tentative ? t("弱倾向") : t("难以区分")}</dd>
        )}
        {lead && (hasReceipt || fingerprint || fingerprintConflict) && (
          <dd className="id-detail">{t("按回复特征独立比对")}</dd>
        )}
      </div>
      <div>
        <dt>{t("标识比较")}</dt>
        {checks.map(([text, warn], index) => (
          <dd
            key={text}
            className={index ? "id-detail" : undefined}
            data-warn={warn}
            data-empty={empty}
          >
            {text}
          </dd>
        ))}
      </div>
      {!pending && !sentLead && <ProbeEvidence row={row} />}
    </dl>
  );
}
