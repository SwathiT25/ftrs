import PageHeader from "../../components/common/PageHeader/PageHeader";
import LogViewer from "../../components/logs/LogViewer";

import { getLogs, getLogMetadata } from "../../services/element";

export default function ElementLogsPage() {
    return (
        <>
            <PageHeader
                title="Logs"
                subtitle="Monitor Element pipeline execution logs"
            />

            <LogViewer
                platform="element"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
                refreshMs={10000}
            />
        </>
    );
}