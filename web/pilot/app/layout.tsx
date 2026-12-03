import type { ReactNode } from "react";

/** Minimal pilot layout without the Operations shell or providers. */
export default function Layout({ children }: { children: ReactNode }) {
  return <html lang="en"><body>{children}</body></html>;
}
