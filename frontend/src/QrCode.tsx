import qrcode from "qrcode-generator";
import { useMemo } from "react";

/** A QR code drawn in the page as SVG (no image service, no HTML injection): the secret in it never leaves the
 *  browser. A 4-module white margin, as scanners expect. */
export function QrCode({ text, label, size = 200 }: { text: string; label: string; size?: number }) {
  const { path, side } = useMemo(() => {
    const qr = qrcode(0, "M");
    qr.addData(text);
    qr.make();
    const n = qr.getModuleCount(), margin = 4;
    let d = "";
    for (let row = 0; row < n; row++)
      for (let col = 0; col < n; col++)
        if (qr.isDark(row, col)) d += `M${col + margin} ${row + margin}h1v1h-1z`;
    return { path: d, side: n + 2 * margin };
  }, [text]);
  return (
    <svg role="img" aria-label={label} viewBox={`0 0 ${side} ${side}`} width={size} height={size} shapeRendering="crispEdges">
      <rect width={side} height={side} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  );
}
