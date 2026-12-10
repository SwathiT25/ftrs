import PageHeader from "../../components/common/PageHeader/PageHeader";
import LogViewer from "../../components/logs/LogViewer";
import { getLogs, getLogMetadata } from "../../services/telegramLogs";

export default function TelegramLogsPage() {
    return (
        <>
            <PageHeader
                title="Telegram Logs"
                subtitle="Monitor Telegram channel scraping execution logs"
            />
            <LogViewer
                platform="telegram"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
