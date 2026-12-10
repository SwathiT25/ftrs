import { Stack } from "@mui/material";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import LogViewer from "../../components/logs/LogViewer";

import {
    getLogs,
    getLogMetadata,
} from "../../services/whatsappLogs";

export default function WhatsAppLogsPage() {

    return (

        <Stack spacing={3}>

            <PageHeader
                title="Logs"
                subtitle="Inspect WhatsApp channel monitor pipeline run logs"
            />

            <LogViewer
                platform="whatsapp"
                getLogsFn={getLogs}
                getMetadataFn={getLogMetadata}
            />

        </Stack>

    );

}
