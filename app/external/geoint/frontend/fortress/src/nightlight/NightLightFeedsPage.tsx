/** The NASA/VIIRS ingest, kept inside the Night light workspace (not in medium-resolution Data feeds). */
import FeedsPage from "../feeds/FeedsPage";

export default function NightLightFeedsPage() {
  return <FeedsPage onlyFeed="nightlight" />;
}
