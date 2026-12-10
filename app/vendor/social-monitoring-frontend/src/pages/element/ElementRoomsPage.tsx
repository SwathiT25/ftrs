import { useMemo, useRef, useState } from "react";

import { Button, Stack } from "@mui/material";
import AddRoundedIcon from "@mui/icons-material/AddRounded";
import { useQueryClient } from "@tanstack/react-query";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import AppDialog from "../../components/common/AppDialog/AppDialog";
import PageHeader from "../../components/common/PageHeader/PageHeader";

import ElementRoomTable from "../../components/element/ElementRoomTable";
import ElementRoomForm, {
    type ElementRoomFormHandle,
    type ElementRoomFormValues,
} from "../../components/element/ElementRoomForm";

import {
    addElementRoom,
    updateElementRoom,
    deleteElementRoom,
    toggleElementRoom,
} from "../../services/element";
import type { ElementRoom } from "../../types/element";

const emptyValues: ElementRoomFormValues = {
    room_name: "",
    matrix_room_id: "",
    room_alias: "",
};

const QUERY_KEY = ["element-rooms"];

export default function ElementRoomsPage() {
    const [open, setOpen] = useState(false);
    const [confirmOpen, setConfirmOpen] = useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);
    const [snackbarMessage, setSnackbarMessage] = useState("");
    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selected, setSelected] = useState<ElementRoom | null>(null);
    const [deleteId, setDeleteId] = useState<number | null>(null);

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const queryClient = useQueryClient();
    const formRef = useRef<ElementRoomFormHandle>(null);

    const defaultValues = useMemo<ElementRoomFormValues>(
        () =>
            selected
                ? {
                    room_name: selected.room_name,
                        matrix_room_id: selected.matrix_room_id,
                        room_alias: selected.room_alias ?? "",
                }
                : emptyValues,
        [selected],
    );

    function notify(severity: typeof snackbarSeverity, message: string) {
        setSnackbarSeverity(severity);
        setSnackbarMessage(message);
        setSnackbarOpen(true);
    }

    async function handleSave(values: ElementRoomFormValues) {
        try {
            setSaving(true);

            const result =
                selected === null
                    ? await addElementRoom(
                        values.room_name,
                        values.matrix_room_id,
                        values.room_alias,
                    )
                    : await updateElementRoom(
                        selected.id,
                        values.room_name,
                        values.matrix_room_id,
                        values.room_alias,
                    );

            if (result.success) {
                notify(
                    "success",
                    selected === null
                        ? "Room added successfully."
                        : "Room updated successfully.",
                );
            } else {
                notify(
                    "warning",
                    selected === null
                        ? "Room already exists or is invalid."
                        : "Unable to update room.",
                );
            }

            await queryClient.invalidateQueries({ queryKey: QUERY_KEY });

            setSelected(null);
            setOpen(false);
        } catch {
            notify("error", "Unable to save room.");
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete() {
        if (deleteId === null) return;

        try {
            setDeleting(true);

            const result = await deleteElementRoom(deleteId);

            if (result.success) {
                notify("success", "Room deleted successfully.");
                await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
            } else {
                notify("warning", "Unable to delete room.");
            }
        } catch {
            notify("error", "Unable to delete room.");
        } finally {
            setDeleting(false);
            setDeleteId(null);
            setConfirmOpen(false);
        }
    }

    async function handleToggle(row: ElementRoom) {
        try {
            await toggleElementRoom(row.id, !row.enabled);
            await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
        } catch {
            notify("error", "Unable to update room.");
        }
    }

    return (
        <Stack spacing={3}>
            <PageHeader
                title="Rooms"
                subtitle="Manage monitored Element rooms. Every enabled room is collected on each run."
                actions={
                    <Button
                        variant="contained"
                        startIcon={<AddRoundedIcon />}
                        onClick={() => setOpen(true)}
                    >
                        Add Room
                    </Button>
                }
            />

            <ElementRoomTable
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
                title={selected === null ? "Add Room" : "Edit Room"}
                submitText={selected === null ? "Add" : "Save Changes"}
                onClose={() => {
                    setOpen(false);
                    setSelected(null);
                }}
                onSubmit={() => formRef.current?.submit()}
                loading={saving}
                submitDisabled={saving}
            >
                <ElementRoomForm
                    ref={formRef}
                    defaultValues={defaultValues}
                    onValidSubmit={handleSave}
                />
            </AppDialog>

            <ConfirmDialog
                open={confirmOpen}
                title="Delete Room"
                message="Are you sure you want to delete this room?"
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
