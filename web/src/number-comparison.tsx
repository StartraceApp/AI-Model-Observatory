import { useI18n } from "./i18n";

export type NumberComparison = {
  model: string;
  prior_lead: string;
  current_lead: string;
};

export function NumberHistory({ value }: { value?: NumberComparison }) {
  const { t } = useI18n();
  if (!value) return null;
  const { prior_lead: before, current_lead: after } = value;
  return before === after ? (
    <p>{t("和上次一样，数字题最像 {after}。", { after })}</p>
  ) : (
    <p className="probe-warning">
      {t("这次的数字题更像 {after}，上次更像 {before}。仅供核对，不能确认聊天换模。", { before, after })}
    </p>
  );
}
