import PageHeader from "../../components/common/PageHeader/PageHeader";

import LogViewer from "../../components/logs/LogViewer";
import {
    getLogs,
    getLogMetadata,
} from "../../services/logs";


export default function LogsPage() {

    return (

        <>

            <PageHeader

                title="Logs"

                subtitle="Monitor pipeline execution logs"

            />

            <LogViewer
                platform="youtube"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />

        </>

    );

}