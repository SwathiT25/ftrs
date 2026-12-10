import PageHeader from "../../components/common/PageHeader/PageHeader";
import LogViewer from "../../components/logs/LogViewer";

import { getLogs, getLogMetadata } from "../../services/truecaller";

export default function TruecallerLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor Truecaller pipeline execution logs"
            />

            <LogViewer
                platform="truecaller"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
