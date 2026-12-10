import PageHeader from "../../components/common/PageHeader/PageHeader";

import LogViewer from "../../components/logs/LogViewer";

import {
    getLogs,
    getLogMetadata,
} from "../../services/redditLogs";

export default function RedditLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor pipeline execution logs"
            />

            <LogViewer
                platform="reddit"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}