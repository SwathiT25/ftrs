import PageHeader from "../../components/common/PageHeader/PageHeader";

import LogViewer from "../../components/logs/LogViewer";

import {
    getLogs,
    getLogMetadata,
} from "../../services/snapchatLogs";

export default function SnapchatLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor Snapchat pipeline execution logs"
            />

            <LogViewer
                platform="snapchat"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}