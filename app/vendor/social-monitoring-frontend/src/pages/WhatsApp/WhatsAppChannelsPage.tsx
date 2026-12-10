import {

    Button,

    Stack,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import { useMemo, useRef, useState } from "react";

import type { WhatsappChannel } from "../../types/whatsapp";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import {
    createChannel,
    updateChannel,
    deleteChannel,
    toggleChannel,
} from "../../services/whatsappChannels";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import WhatsappChannelTable from "../../components/channels/WhatsappChannelTable";

import WhatsappChannelForm, {
    type WhatsappChannelFormHandle,
    type WhatsappChannelFormValues,
} from "../../components/channels/WhatsappChannelForm";

import PageHeader from "../../components/common/PageHeader/PageHeader";

const emptyValues: WhatsappChannelFormValues = {

    name: "",

};

export default function WhatsAppChannelsPage() {

    const [open, setOpen] = useState(false);

    const [confirmOpen, setConfirmOpen] =
        useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);

    const [snackbarMessage, setSnackbarMessage] = useState("");

    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selectedChannel, setSelectedChannel] =
        useState<WhatsappChannel | null>(null);

    const [channelToDelete, setChannelToDelete] =
        useState<WhatsappChannel | null>(null);

    const queryClient = useQueryClient();

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const formRef = useRef<WhatsappChannelFormHandle>(null);

    const editDefaultValues = useMemo<WhatsappChannelFormValues>(() => {

        if (!selectedChannel) {

            return emptyValues;

        }

        return {

            name: selectedChannel.name,

        };

    }, [selectedChannel]);

    async function handleSaveChannel(values: WhatsappChannelFormValues) {

        try {

            setSaving(true);

            const result = selectedChannel === null
                ? await createChannel(values.name)
                : await updateChannel(selectedChannel.id, values.name);

            if (result.success) {

                setSnackbarSeverity("success");

                setSnackbarMessage(
                    selectedChannel === null
                        ? "Channel added successfully."
                        : "Channel updated successfully."
                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(
                    selectedChannel === null
                        ? "Channel already exists."
                        : "Unable to update channel."
                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["whatsapp-channels"],
            });

            setSelectedChannel(null);

            setOpen(false);

            setSaving(false);

        }

        catch {

            setSaving(false);

            setSnackbarSeverity("error");

            setSnackbarMessage("Unable to save channel.");

            setSnackbarOpen(true);

        }

    }

    async function handleDeleteChannel() {

        if (channelToDelete === null) {

            return;

        }

        setDeleting(true);

        const result = await deleteChannel(

            channelToDelete.id

        );

        if (result.success) {

            setSnackbarSeverity("success");

            setSnackbarMessage(

                "Channel deleted successfully."

            );

            await queryClient.invalidateQueries({

                queryKey: ["whatsapp-channels"],

            });

            setDeleting(false);

        }

        setChannelToDelete(null);

        setConfirmOpen(false);

        setSnackbarOpen(true);

    }

    async function handleToggleChannel(
        row: WhatsappChannel,
    ) {

        await toggleChannel(

            row.id

        );

        await queryClient.invalidateQueries({

            queryKey: ["whatsapp-channels"],

        });

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Channels"

                subtitle="Manage monitored WhatsApp channels"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => setOpen(true)}

                    >

                        Add Channel

                    </Button>

                }

            />

            <WhatsappChannelTable

                onEdit={(row) => {

                    setSelectedChannel(row);

                    setOpen(true);

                }}

                onDelete={(row) => {

                    setChannelToDelete(row);

                    setConfirmOpen(true);

                }}

                onToggle={handleToggleChannel}

            />

            <AppDialog

                open={open}

                title={
                    selectedChannel === null
                        ? "Add Channel"
                        : "Edit Channel"
                }
                submitText={
                    selectedChannel === null
                        ? "Add"
                        : "Save Changes"
                }

                onClose={() => {

                    setOpen(false);

                    setSelectedChannel(null);

                }}
                onSubmit={() => formRef.current?.submit()}

                loading={saving}

                submitDisabled={saving}

            >

                <WhatsappChannelForm

                    ref={formRef}

                    defaultValues={editDefaultValues}

                    onValidSubmit={handleSaveChannel}

                />

            </AppDialog>

            <ConfirmDialog

                open={confirmOpen}

                title="Delete Channel"

                message={`Delete "${channelToDelete?.name}" channel from monitoring?`}

                onCancel={() => {

                    setConfirmOpen(false);

                    setChannelToDelete(null);

                }}

                onConfirm={handleDeleteChannel}

                loading={deleting}

            />

            <AppSnackbar

                open={snackbarOpen}

                message={snackbarMessage}

                severity={snackbarSeverity}

                onClose={() => setSnackbarOpen(false)}

            />

        </Stack>

    );

}
