import { useMemo, useRef, useState } from "react";

import { Button, Stack } from "@mui/material";
import AddRoundedIcon from "@mui/icons-material/AddRounded";
import { useQueryClient } from "@tanstack/react-query";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import AppDialog from "../../components/common/AppDialog/AppDialog";
import PageHeader from "../../components/common/PageHeader/PageHeader";

import RocketChatChannelTable from "../../components/rocketChat/RocketChatChannelTable";
import RocketChatChannelForm, {
    type RocketChatChannelFormHandle,
    type RocketChatChannelFormValues,
} from "../../components/rocketChat/RocketChatChannelForm";

import {
    addRocketChatChannel,
    updateRocketChatChannel,
    deleteRocketChatChannel,
    toggleRocketChatChannel,
} from "../../services/rocketChat";
import type { RocketChatChannel } from "../../types/rocketChat";

const emptyValues: RocketChatChannelFormValues = {
    name: "",
    channel_id: "",
};

const QUERY_KEY = ["rocket-chat-channels"];

export default function RocketChatChannelsPage() {
    const [open, setOpen] = useState(false);
    const [confirmOpen, setConfirmOpen] = useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);
    const [snackbarMessage, setSnackbarMessage] = useState("");
    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selected, setSelected] = useState<RocketChatChannel | null>(null);
    const [deleteId, setDeleteId] = useState<number | null>(null);

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const queryClient = useQueryClient();
    const formRef = useRef<RocketChatChannelFormHandle>(null);

    const defaultValues = useMemo<RocketChatChannelFormValues>(
        () =>
            selected
                ? {
                    name: selected.name,
                        channel_id: selected.channel_id,
                }
                : emptyValues,
        [selected],
    );

    function notify(severity: typeof snackbarSeverity, message: string) {
        setSnackbarSeverity(severity);
        setSnackbarMessage(message);
        setSnackbarOpen(true);
    }

    async function handleSave(values: RocketChatChannelFormValues) {
        try {
            setSaving(true);

            const result =
                selected === null
                    ? await addRocketChatChannel(values.name, values.channel_id)
                    : await updateRocketChatChannel(
                        selected.id,
                        values.name,
                        values.channel_id,
                    );

            if (result.success) {
                notify(
                    "success",
                    selected === null
                        ? "Channel added successfully."
                        : "Channel updated successfully.",
                );
            } else {
                notify(
                    "warning",
                    selected === null
                        ? "Channel already exists or is invalid."
                        : "Unable to update channel.",
                );
            }

            await queryClient.invalidateQueries({ queryKey: QUERY_KEY });

            setSelected(null);
            setOpen(false);
        } catch {
            notify("error", "Unable to save channel.");
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete() {
        if (deleteId === null) return;

        try {
            setDeleting(true);

            const result = await deleteRocketChatChannel(deleteId);

            if (result.success) {
                notify("success", "Channel deleted successfully.");
                await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
            } else {
                notify("warning", "Unable to delete channel.");
            }
        } catch {
            notify("error", "Unable to delete channel.");
        } finally {
            setDeleting(false);
            setDeleteId(null);
            setConfirmOpen(false);
        }
    }

    async function handleToggle(row: RocketChatChannel) {
        try {
            await toggleRocketChatChannel(row.id, !row.enabled);
            await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
        } catch {
            notify("error", "Unable to update channel.");
        }
    }

    return (
        <Stack spacing={3}>
            <PageHeader
                title="Channels"
                subtitle="Manage monitored Rocket.Chat channels. Every enabled channel is collected on each run."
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

            <RocketChatChannelTable
                onEdit={(row) => {
                    setSelected(row);
                    setOpen(true);
                }}
                onDelete={(row) => {
                    setDeleteId(row.id);
                    setConfirmOpen(true);
                }}
                onToggle={handleToggle}
            />

            <AppDialog
                open={open}
                title={selected === null ? "Add Channel" : "Edit Channel"}
                submitText={selected === null ? "Add" : "Save Changes"}
                onClose={() => {
                    setOpen(false);
                    setSelected(null);
                }}
                onSubmit={() => formRef.current?.submit()}
                loading={saving}
                submitDisabled={saving}
            >
                <RocketChatChannelForm
                    ref={formRef}
                    defaultValues={defaultValues}
                    onValidSubmit={handleSave}
                />
            </AppDialog>

            <ConfirmDialog
                open={confirmOpen}
                title="Delete Channel"
                message="Are you sure you want to delete this channel?"
                onCancel={() => {
                    setConfirmOpen(false);
                    setDeleteId(null);
                }}
                onConfirm={handleDelete}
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
