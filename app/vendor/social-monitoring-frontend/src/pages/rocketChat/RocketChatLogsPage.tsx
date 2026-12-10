import PageHeader from "../../components/common/PageHeader/PageHeader";
import LogViewer from "../../components/logs/LogViewer";

import { getLogs, getLogMetadata } from "../../services/rocketChat";

export default function RocketChatLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor Rocket.Chat pipeline execution logs"
            />

            <LogViewer
                platform="rocket_chat"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />
        </>
    );
}
