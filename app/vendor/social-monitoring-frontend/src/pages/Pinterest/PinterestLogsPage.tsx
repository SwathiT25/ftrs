import PageHeader from "../../components/common/PageHeader/PageHeader";

import LogViewer from "../../components/logs/LogViewer";

import {
    getLogs,
    getLogMetadata,
} from "../../services/pinterestLogs";

export default function PinterestLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor pipeline execution logs"
            />

            <LogViewer
                platform="pinterest"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
