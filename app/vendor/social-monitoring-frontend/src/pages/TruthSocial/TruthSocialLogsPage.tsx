import PageHeader from "../../components/common/PageHeader/PageHeader";

import LogViewer from "../../components/logs/LogViewer";

import {
    getLogs,
    getLogMetadata,
} from "../../services/truthsocialLogs";

export default function TruthSocialLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor pipeline execution logs"
            />

            <LogViewer
                platform="truthsocial"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
