import PageHeader from "../../components/common/PageHeader/PageHeader";

import LogViewer from "../../components/logs/LogViewer";

import {
    getLogs,
    getLogMetadata,
} from "../../services/weiboLogs";

export default function WeiboLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor pipeline execution logs"
            />

            <LogViewer
                platform="weibo"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
