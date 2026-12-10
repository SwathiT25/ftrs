/**
 * The one steady screen shown while GeoInt starts and while it signs the person in through SNSF. It is the SAME markup and styling as the splash
 * painted by index.html before any JavaScript arrives (class `geoint-boot`, defined there), so the page does not flash between "Loading",
 * "Signing you in" and a login card.
 */
export function BootSplash({ text }: { text: string }) {
  let light = false;
  try {
    light = (new URLSearchParams(window.location.search).get("theme") || window.sessionStorage.getItem("geoint.boot-theme")) === "light";
  } catch { /* storage blocked: dark */ }
  return (
    <div className={`geoint-boot${light ? " light" : ""}`} role="status">
      <i />
      <span>{text}</span>
    </div>
  );
}
