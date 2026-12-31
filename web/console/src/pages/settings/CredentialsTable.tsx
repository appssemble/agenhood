import { Fragment, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import { useRenameCredential, useSetCredentialOrder } from "../../api/queries";
import type { Credential } from "../../api/types";
import { useToast } from "../../components/Toast";
import { groupByProvider, moved, orderHint } from "../../lib/credentialOrder";
import { cx } from "../../lib/cx";
import { formatDate } from "../../lib/format";
import { Avatar } from "../../ui/Avatar";
import { Button } from "../../ui/Button";
import { EmptyRow } from "../../ui/EmptyState";
import { Icons } from "../../ui/Icon";
import { Pill } from "../../ui/Pill";
import { Input } from "../../ui/inputs";

const errorText = (err: unknown) => (err instanceof ApiError ? err.message : undefined);

export function CredentialsTable({ credentials, providerLabel, onRemove }: {
  credentials: Credential[];
  providerLabel: (provider: string) => string;
  onRemove: (c: Credential) => void;
}) {
  const setOrder = useSetCredentialOrder();
  const toast = useToast();
  const [dragged, setDragged] = useState<Credential | null>(null);
  const [overId, setOverId] = useState<string | null>(null);

  async function move(group: Credential[], from: number, to: number) {
    if (from === to || setOrder.isPending) return;
    const { provider } = group[from];
    try {
      await setOrder.mutateAsync({ provider, credential_ids: moved(group, from, to).map((c) => c.id) });
      toast.success(`${providerLabel(provider)} order saved`);
    } catch (err) {
      toast.error("Couldn't save the order", errorText(err));
    }
  }

  function endDrag() {
    setDragged(null);
    setOverId(null);
  }

  return (
    <div className="card flush">
      <div className="tbl-wrap">
        <table className="tbl">
          <thead>
            <tr>
              <th style={{ width: 130 }}>Order</th>
              <th>Method</th>
              <th>Identifier</th>
              <th>Status</th>
              <th>Added by</th>
              <th style={{ width: 110, textAlign: "right" }} />
            </tr>
          </thead>
          <tbody>
            {groupByProvider(credentials).map((group) => {
              const items = group.credentials;
              const orderable = items.length > 1;
              return (
                <Fragment key={group.provider}>
                  <tr className="cred-group">
                    <td colSpan={6}>
                      <b>{providerLabel(group.provider)}</b>
                      <span>{orderHint(group)}</span>
                    </td>
                  </tr>
                  {items.map((c, i) => {
                    const accepts = dragged?.provider === c.provider;
                    return (
                      <tr
                        key={c.id}
                        data-testid="credential-row"
                        data-id={c.id}
                        className={cx(dragged?.id === c.id && "cred-dragging", overId === c.id && "cred-over")}
                        draggable={orderable}
                        onDragStart={() => setDragged(c)}
                        onDragEnd={endDrag}
                        onDragOver={(e) => {
                          if (!accepts) return;
                          e.preventDefault();
                          setOverId(c.id);
                        }}
                        onDrop={(e) => {
                          e.preventDefault();
                          if (accepts) void move(items, items.findIndex((x) => x.id === dragged.id), i);
                          endDrag();
                        }}
                      >
                        <td>
                          {orderable && (
                            <div className="cred-order">
                              <Icons.Grip w={16} className="icon cred-grip" />
                              <span className={cx("cred-rank", i === 0 && "first")}>{i + 1}</span>
                              <span>
                                <Button variant="ghost" size="icon" className="btn-sm" aria-label="Move up"
                                  disabled={i === 0} onClick={() => move(items, i, i - 1)}>
                                  <Icons.ArrowUp />
                                </Button>
                                <Button variant="ghost" size="icon" className="btn-sm" aria-label="Move down"
                                  disabled={i === items.length - 1} onClick={() => move(items, i, i + 1)}>
                                  <Icons.ArrowDown />
                                </Button>
                              </span>
                            </div>
                          )}
                        </td>
                        <CredentialCells credential={c} />
                        <td style={{ textAlign: "right" }}>
                          <Button variant="danger" size="sm" onClick={() => onRemove(c)}>Remove</Button>
                        </td>
                      </tr>
                    );
                  })}
                </Fragment>
              );
            })}
            {credentials.length === 0 && (
              <EmptyRow
                colSpan={6}
                icon="Credentials"
                title="No credentials yet"
                description="Tasks will fail until you add an API key or connect a subscription."
              />
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function CredentialCells({ credential: c }: { credential: Credential }) {
  const isSub = c.auth_method === "oauth_subscription";
  return (
    <>
      <td>
        <div className="cred-order">
          <Pill tone="info">{isSub ? "Subscription" : "API key"}</Pill>
          <CredentialName credential={c} />
        </div>
      </td>
      <td>
        <span className="chip" style={{ fontSize: 11.5, padding: "4px 8px" }}>
          {isSub ? `acct …${c.account_tail ?? ""}` : `…${c.last4 ?? ""}`}
        </span>
      </td>
      <td>
        {c.status === "reauth_required" ? (
          <Pill tone="warn"><Icons.Warn w={12} /> Reauth required</Pill>
        ) : (
          <Pill tone="running"><span className="dot" /> Connected</Pill>
        )}
      </td>
      <td>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <Avatar name={c.created_by} size={24} />
          <div style={{ display: "flex", flexDirection: "column", lineHeight: 1.3 }}>
            <span style={{ fontSize: 12.5 }}>{c.created_by}</span>
            <span className="id" style={{ fontSize: 11 }}>{formatDate(c.created_at)}</span>
          </div>
        </div>
      </td>
    </>
  );
}

function CredentialName({ credential: c }: { credential: Credential }) {
  const rename = useRenameCredential();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const cancelled = useRef(false);

  async function save(name: string) {
    setEditing(false);
    if (cancelled.current || name.trim() === (c.label ?? "")) return;
    try {
      await rename.mutateAsync({ id: c.id, label: name.trim() || null });
    } catch (err) {
      toast.error("Couldn't rename the credential", errorText(err));
    }
  }

  if (editing) {
    return (
      <Input
        autoFocus
        aria-label="Credential name"
        placeholder="Team plan"
        maxLength={60}
        defaultValue={c.label ?? ""}
        style={{ width: 160, padding: "4px 8px", fontSize: 12.5 }}
        onBlur={(e) => void save(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Enter" && e.key !== "Escape") return;
          cancelled.current = e.key === "Escape";
          e.currentTarget.blur();
        }}
      />
    );
  }
  return (
    <>
      {c.label && <span style={{ fontSize: 12.5 }}>{c.label}</span>}
      <Button variant="ghost" size="icon" className="btn-sm" aria-label="Rename" title="Rename"
        onClick={() => { cancelled.current = false; setEditing(true); }}>
        <Icons.Pencil w={12} />
      </Button>
    </>
  );
}
