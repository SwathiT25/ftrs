import PageHeader from "../../components/common/PageHeader/PageHeader";
import LogViewer from "../../components/logs/LogViewer";

import { getLogs, getLogMetadata } from "../../services/baiduTieba";

export default function BaiduTiebaLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor Baidu Tieba pipeline execution logs"
            />

            <LogViewer
                platform="baidu_tieba"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
