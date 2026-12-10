import PageHeader from "../../components/common/PageHeader/PageHeader";
import LogViewer from "../../components/logs/LogViewer";
import { getLogs, getLogMetadata } from "../../services/wechat";

export default function WechatLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor WeChat pipeline execution logs"
            />
            <LogViewer
                platform="wechat"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
