"use client";
import {useLocale} from '@/lib/locale';

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import {createPortal} from 'react-dom';
import { IconAlertCircle, IconCheck, IconInfoCircle, IconLoader2, IconX } from "@tabler/icons-react";

type ToastKind = "success" | "error" | "warning" | "info" | "loading";
type ToastItem = { id: number; kind: ToastKind; title: string; description?: string };
type ToastContextValue = {
  success: (title: string, description?: string) => void;
  error: (title: string, description?: string) => void;
  info: (title: string, description?: string) => void;
  warning: (title: string, description?: string) => void;
  loading: (title: string, description?: string) => number;
  update: (id: number, kind: ToastKind, title: string, description?: string) => void;
  dismiss: (id: number) => void;
};

const ToastContext = createContext<ToastContextValue | null>(null);

export function ToastProvider({ children }: { children: React.ReactNode }) {
 const {t}=useLocale();
  const [items, setItems] = useState<ToastItem[]>([]);
  const [dialogHost, setDialogHost] = useState<HTMLDialogElement | null>(null);
  const nextId = useRef(0);

  useEffect(() => {
    const update = () => setDialogHost(Array.from(document.querySelectorAll<HTMLDialogElement>('dialog[open]')).at(-1) || null);
    update();
    const observer = new MutationObserver(update);
    observer.observe(document.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['open']});
    return () => observer.disconnect();
  }, []);

  const push = useCallback((kind: ToastKind, title: string, description?: string) => {
    const id = ++nextId.current;
    setItems((current) => kind !== 'loading' && current.some(item => item.kind === kind && item.title === title && item.description === description)
      ? current : [...current.slice(-3), { id, kind, title, description }]);
    return id;
  }, []);

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id));
  }, []);
  const update = useCallback((id: number, kind: ToastKind, title: string, description?: string) => {
    setItems(current => current.map(item => item.id === id ? {...item, kind, title, description} : item));
  }, []);

  const value = useMemo<ToastContextValue>(() => ({
    success: (title, description) => push("success", title, description),
    error: (title, description) => push("error", title, description),
    info: (title, description) => push("info", title, description),
    warning: (title, description) => push("warning", title, description),
    loading: (title, description) => push("loading", title, description),
    update,
    dismiss,
  }), [push, update, dismiss]);

  const region = <div className="toast-region" role="region" aria-label={t("Notifications")} aria-live="polite" aria-relevant="additions text">
      {items.map((item) => <Toast key={item.id} item={item} dismiss={dismiss} />)}
    </div>;
  return <ToastContext.Provider value={value}>
    {children}
    {dialogHost ? createPortal(region, dialogHost) : region}
  </ToastContext.Provider>;
}

function Toast({ item, dismiss }: { item: ToastItem; dismiss: (id: number) => void }) {
 const {t}=useLocale();
  useEffect(() => {
    if (item.kind === 'loading') return;
    const timer = window.setTimeout(() => dismiss(item.id), item.kind === "error" ? 7000 : 4800);
    return () => window.clearTimeout(timer);
  }, [dismiss, item.id, item.kind]);

  const Icon = item.kind === "success" ? IconCheck : item.kind === "error" || item.kind === 'warning' ? IconAlertCircle : item.kind === 'loading' ? IconLoader2 : IconInfoCircle;
  return <article className={`toast toast-${item.kind}`} role={item.kind === "error" ? "alert" : "status"}>
    <span className="toast-icon" aria-hidden="true"><Icon size={18} stroke={1.8}/></span>
    <span className="toast-copy"><strong>{t(item.title)}</strong>{item.description && <span>{t(item.description)}</span>}</span>
    <button className="toast-close" type="button" aria-label={t("Dismiss notification")} onClick={() => dismiss(item.id)}><IconX size={16}/></button>
  </article>;
}

export function useToast() {
  const value = useContext(ToastContext);
  if (!value) throw new Error("ToastProvider is required");
  return value;
}
