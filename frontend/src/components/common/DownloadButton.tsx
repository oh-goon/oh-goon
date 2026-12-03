import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

interface DownloadButtonProps {
  children: ReactNode;
  filename: string;
  load: () => Promise<Blob>;
  title?: string;
}

export function DownloadButton({ children, filename, load, title }: DownloadButtonProps) {
  const { t } = useTranslation();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  async function download() {
    setPending(true);
    setFailed(false);
    try {
      const url = URL.createObjectURL(await load());
      try {
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        link.click();
      } finally {
        window.setTimeout(() => URL.revokeObjectURL(url), 0);
      }
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
  }

  return <>
    <button className="button button--secondary" type="button" disabled={pending} title={title}
      onClick={() => void download()}>{children}</button>
    {failed ? <small role="alert">{t("common.downloadFailed")}</small> : null}
  </>;
}
