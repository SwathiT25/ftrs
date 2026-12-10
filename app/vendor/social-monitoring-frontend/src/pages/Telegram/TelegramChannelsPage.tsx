import {

    Button,

    Stack,

} from "@mui/material";

import { useMemo, useRef, useState } from "react";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSnackbar } from "../../hooks/useSnackbar";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import {
    getTelegramChannels,
    createTelegramChannel,
    updateTelegramChannel,
    deleteTelegramChannel,
    toggleTelegramChannel,
} from "../../services/telegramChannels";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import ChannelForm, {
    type ChannelFormHandle,
    type ChannelFormValues,
} from "../../components/channels/ChannelForm";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import PageHeader from "../../components/common/PageHeader/PageHeader";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import ChannelTable from "../../components/channels/ChannelTable";

import type { TelegramChannel } from "../../types/telegramPipeline";

const emptyValues: ChannelFormValues = {

    name: "",

    url: "",

    channelId: "",

};

// Same page structure as pages/Channels/ChannelsPage.tsx (YouTube), just
// pointed at the Telegram channel endpoints/service. Kept in sync
// deliberately -- if you change one, check the other.
export default function TelegramChannelsPage() {

    const [addOpen, setAddOpen] = useState(false);

    const [editOpen, setEditOpen] = useState(false);

    const [deleteOpen, setDeleteOpen] = useState(false);

    const [selectedChannel, setSelectedChannel] =
        useState<TelegramChannel | null>(null);

    const queryClient = useQueryClient();
    const snackbar = useSnackbar();

    const formRef = useRef<ChannelFormHandle>(null);

    const editDefaultValues = useMemo<ChannelFormValues>(() => {

        if (!selectedChannel) {

            return emptyValues;

        }

        return {

            name: selectedChannel.name,

            url: selectedChannel.url,

            channelId: selectedChannel.channel_id,

        };

    }, [selectedChannel]);

    const addMutation = useMutation({

        mutationFn: (values: ChannelFormValues) =>

            createTelegramChannel(

                values.name,

                values.url,

                values.channelId,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["telegram-channels"],

            });

            setAddOpen(false);

            snackbar.showSnackbar(

                "Telegram channel added successfully."

            );

        },

        onError: () => {
            snackbar.showSnackbar("Failed to add Telegram channel.", "error");
        },

    });

    const editMutation = useMutation({

        mutationFn: (values: ChannelFormValues) =>

            updateTelegramChannel(

                selectedChannel!.id,

                values.name,

                values.url,

                values.channelId,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["telegram-channels"],

            });

            setEditOpen(false);
            snackbar.showSnackbar(

                "Telegram channel updated successfully."

            );

            setSelectedChannel(null);

        },

        onError: () => {
            snackbar.showSnackbar("Failed to update Telegram channel.", "error");
        },

    });

    const deleteMutation = useMutation({

        mutationFn: () =>

            deleteTelegramChannel(

                selectedChannel!.id,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["telegram-channels"],

            });

            setDeleteOpen(false);
            snackbar.showSnackbar(

                "Telegram channel deleted successfully."

            );

            setSelectedChannel(null);

        },

        onError: () => {
            snackbar.showSnackbar("Failed to delete Telegram channel.", "error");
        },

    });

    const toggleMutation = useMutation({

        mutationFn: (id: number) =>

            toggleTelegramChannel(id),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["telegram-channels"],

            });
            snackbar.showSnackbar(

                "Telegram channel updated successfully."

            );

        },

        onError: () => {
            snackbar.showSnackbar("Failed to toggle channel status.", "error");
        },

    });

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Telegram Channels"

                subtitle="Manage monitored Telegram channels"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => setAddOpen(true)}

                    >

                        Add Channel

                    </Button>

                }

            />

            <ChannelTable

                queryKey={["telegram-channels"]}

                queryFn={getTelegramChannels}

                csvFileName="telegram_channels"

                onEdit={(row) => {

                    setSelectedChannel(row);

                    setEditOpen(true);

                }}

                onDelete={(row) => {

                    setSelectedChannel(row);

                    setDeleteOpen(true);

                }}

                onToggle={(row) => {

                    toggleMutation.mutate(row.id);

                }}

            />

            <AppDialog

                open={addOpen}

                title="Add Telegram Channel"

                onClose={() => setAddOpen(false)}

                onSubmit={() => formRef.current?.submit()}

                loading={addMutation.isPending}

            >

                <ChannelForm

                    ref={formRef}

                    defaultValues={emptyValues}

                    onValidSubmit={(values) => addMutation.mutate(values)}

                />

            </AppDialog>

            <AppDialog

                open={editOpen}

                title="Edit Telegram Channel"

                onClose={() => {

                    setEditOpen(false);

                    setSelectedChannel(null);

                }}

                onSubmit={() => formRef.current?.submit()}

                loading={editMutation.isPending}

            >

                <ChannelForm

                    ref={formRef}

                    defaultValues={editDefaultValues}

                    onValidSubmit={(values) => editMutation.mutate(values)}

                />

            </AppDialog>

            <ConfirmDialog

                open={deleteOpen}

                title="Delete Channel"

                message={`Delete "${selectedChannel?.name}"?`}

                onCancel={() => {

                    setDeleteOpen(false);

                    setSelectedChannel(null);

                }}

                onConfirm={() =>

                    deleteMutation.mutate()

                }

            />

            <AppSnackbar

                open={snackbar.open}

                message={snackbar.message}

                severity={snackbar.severity}

                onClose={() =>

                    snackbar.setOpen(false)

                }

            />

        </Stack>

    );

}
