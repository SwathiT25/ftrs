import PageHeader from "../../components/common/PageHeader/PageHeader";

import LogViewer from "../../components/logs/LogViewer";

import {
    getLogs,
    getLogMetadata,
} from "../../services/mastodonLogs";

export default function MastodonLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor pipeline execution logs"
            />

            <LogViewer
                platform="mastodon"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
