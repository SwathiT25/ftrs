import {

    Button,

    Stack,

} from "@mui/material";

import { useMemo, useRef, useState } from "react";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSnackbar } from "../../hooks/useSnackbar";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import {
    addChannel,
    updateChannel,
    deleteChannel,
    toggleChannel,
} from "../../services/channels";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import ChannelForm, {
    type ChannelFormHandle,
    type ChannelFormValues,
} from "../../components/channels/ChannelForm";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import PageHeader from "../../components/common/PageHeader/PageHeader";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import ChannelTable from "../../components/channels/ChannelTable";

import type { Channel } from "../../types/channel";

const emptyValues: ChannelFormValues = {

    name: "",

    url: "",

    channelId: "",

};

export default function ChannelsPage() {

    const [addOpen, setAddOpen] = useState(false);

    const [editOpen, setEditOpen] = useState(false);

    const [deleteOpen, setDeleteOpen] = useState(false);

    const [selectedChannel, setSelectedChannel] =
        useState<Channel | null>(null);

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

            channelId: selectedChannel.channel_id ?? "",

        };

    }, [selectedChannel]);

    const addMutation = useMutation({

        mutationFn: (values: ChannelFormValues) =>

            addChannel(

                values.name,

                values.url,

                values.channelId,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["channels"],

            });

            setAddOpen(false);

            snackbar.showSnackbar(

                "Channel added successfully."

            );

        },

    });

    const editMutation = useMutation({

        mutationFn: (values: ChannelFormValues) =>

            updateChannel(

                selectedChannel!.id,

                values.name,

                values.url,

                values.channelId,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["channels"],

            });

            setEditOpen(false);
            snackbar.showSnackbar(

                "Channel updated successfully."

            );

            setSelectedChannel(null);

        },

    });

    const deleteMutation = useMutation({

        mutationFn: () =>

            deleteChannel(

                selectedChannel!.id,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["channels"],

            });

            setDeleteOpen(false);
            snackbar.showSnackbar(

                "Channel deleted successfully."

            );

            setSelectedChannel(null);

        },

    });

    const toggleMutation = useMutation({

        mutationFn: (id: number) =>

            toggleChannel(id),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["channels"],

            });
            snackbar.showSnackbar(

                "Channel updated successfully."

            );

        },

    });

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Channels"

                subtitle="Manage monitored YouTube channels"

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

                title="Add Channel"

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

                title="Edit Channel"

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
