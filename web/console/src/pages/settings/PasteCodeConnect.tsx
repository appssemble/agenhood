import type { ReactNode } from "react";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/inputs";
import { Icons } from "../../ui/Icon";
import { Note } from "../../ui/Note";
import type { PasteCodeProvider } from "../../api/types";

interface ProviderCopy {
  name: string;
  site: string;
  lede: string;
  points: string[];
  warning?: ReactNode;
}

export const PASTE_CODE_COPY: Record<PasteCodeProvider, ProviderCopy> = {
  anthropic: {
    name: "Claude Code",
    site: "Claude",
    lede: "Run tasks on your own Claude Pro/Max subscription instead of a metered API key.",
    points: [
      "Uses your personal Claude plan",
      "Authorize on Claude, then paste the code",
      "Tokens stored encrypted",
    ],
  },
  antigravity: {
    name: "Antigravity",
    site: "Google",
    lede: "Run tasks on a Google Antigravity subscription.",
    points: [
      "Shared by everyone in this workspace",
      "Authorize on Google, then paste the code",
      "Tokens stored encrypted",
    ],
    warning: (
      <>
        <b>Google may suspend this account's Antigravity access.</b> Its terms don't allow using
        this sign-in in other software or sharing it between people. The sign-in also grants access
        to the account's Google Cloud projects, and tasks can use that access while they run. Use an
        account you can afford to lose access to.
      </>
    ),
  },
};

export function PasteCodeConnect({
  provider, authorizeUrl, code, submitting, onCodeChange, onSubmit, onClose,
}: {
  provider: PasteCodeProvider;
  authorizeUrl: string | null;
  code: string;
  submitting: boolean;
  onCodeChange: (code: string) => void;
  onSubmit: () => void;
  onClose: () => void;
}) {
  const copy = PASTE_CODE_COPY[provider];
  return (
    <div className="cred-hero">
      <aside className="cred-hero-aside">
        <span className="cred-hero-badge">
          <Icons.Sparkles style={{ width: 22, height: 22 }} />
        </span>
        <div className="cred-hero-title">Connect {copy.name}</div>
        <p className="cred-hero-lede">{copy.lede}</p>
        <ul className="cred-hero-points">
          {copy.points.map((point) => (
            <li key={point}><Icons.Check style={{ width: 14, height: 14 }} /> {point}</li>
          ))}
        </ul>
      </aside>

      <div className="cred-hero-main">
        <button
          type="button"
          className="btn btn-ghost btn-icon btn-sm cred-hero-close"
          aria-label="Close"
          onClick={onClose}
        >
          <Icons.Close w={15} />
        </button>

        {authorizeUrl ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 16, maxWidth: 460 }}>
            {copy.warning && <Note tone="amber" style={{ fontSize: 12.5 }}>{copy.warning}</Note>}
            <ol className="cred-steps">
              <li>
                <span className="cred-step-n">1</span>
                <div>
                  <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 8 }}>
                    Authorize on {copy.site}
                  </div>
                  <a href={authorizeUrl} target="_blank" rel="noreferrer" className="btn btn-primary" style={{ gap: 6 }}>
                    Open {copy.site} to authorize <Icons.ArrowRight w={14} />
                  </a>
                </div>
              </li>
              <li>
                <span className="cred-step-n">2</span>
                <div style={{ flex: 1 }}>
                  <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 8 }}>
                    Paste the code {copy.site} shows you
                  </div>
                  <Input
                    type="text"
                    aria-label="Authorization code"
                    placeholder="Paste authorization code"
                    value={code}
                    onChange={(e) => onCodeChange(e.target.value)}
                  />
                  <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
                    <Button variant="primary" disabled={!code.trim() || submitting} onClick={onSubmit}>
                      <Icons.Check w={15} /> Connect
                    </Button>
                    <Button variant="ghost" onClick={onClose}>Cancel</Button>
                  </div>
                </div>
              </li>
            </ol>
          </div>
        ) : (
          <span style={{ display: "inline-flex", alignItems: "center", gap: 10, fontSize: 13.5, color: "var(--muted)" }}>
            <span className="cred-spin" />
            Starting a secure connection…
          </span>
        )}
      </div>
    </div>
  );
}
