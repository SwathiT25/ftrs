import { useMemo, useRef, useState } from "react";

import { Button, Stack } from "@mui/material";
import AddRoundedIcon from "@mui/icons-material/AddRounded";
import { useQueryClient } from "@tanstack/react-query";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import AppDialog from "../../components/common/AppDialog/AppDialog";
import PageHeader from "../../components/common/PageHeader/PageHeader";

import TruecallerNumberTable from "../../components/truecaller/TruecallerNumberTable";
import TruecallerNumberForm, {
    type TruecallerNumberFormHandle,
    type TruecallerNumberFormValues,
} from "../../components/truecaller/TruecallerNumberForm";

import {
    addTruecallerNumber,
    updateTruecallerNumber,
    deleteTruecallerNumber,
    toggleTruecallerNumber,
} from "../../services/truecaller";
import type {
    TruecallerNumber,
    TruecallerNumberResult,
} from "../../types/truecaller";

const emptyValues: TruecallerNumberFormValues = {
    number: "",
    group: "general",
};

const QUERY_KEY = ["truecaller-numbers"];

function failureMessage(result: TruecallerNumberResult, adding: boolean): string {
    switch (result.reason) {
        case "duplicate":
            return "This phone number is already in the list.";
        case "invalid":
            return "That is not a valid phone number. Include the country code, e.g. +91 98765 43210.";
        default:
            return adding ? "Unable to add phone number." : "Unable to update phone number.";
    }
}

export default function TruecallerPhoneNumbersPage() {
    const [open, setOpen] = useState(false);
    const [confirmOpen, setConfirmOpen] = useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);
    const [snackbarMessage, setSnackbarMessage] = useState("");
    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selected, setSelected] = useState<TruecallerNumber | null>(null);
    const [deleteId, setDeleteId] = useState<number | null>(null);

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const queryClient = useQueryClient();
    const formRef = useRef<TruecallerNumberFormHandle>(null);

    const defaultValues = useMemo<TruecallerNumberFormValues>(
        () =>
            selected
                ? { number: selected.number, group: selected.group }
                : emptyValues,
        [selected],
    );

    function notify(severity: typeof snackbarSeverity, message: string) {
        setSnackbarSeverity(severity);
        setSnackbarMessage(message);
        setSnackbarOpen(true);
    }

    async function handleSave(values: TruecallerNumberFormValues) {
        try {
            setSaving(true);

            const adding = selected === null;
            const result = adding
                ? await addTruecallerNumber(values.number, values.group)
                : await updateTruecallerNumber(selected.id, values.number, values.group);

            if (result.success) {
                notify(
                    "success",
                    adding
                        ? "Phone number added successfully."
                        : "Phone number updated successfully.",
                );

                await queryClient.invalidateQueries({ queryKey: QUERY_KEY });

                setSelected(null);
                setOpen(false);
            } else {
                // Keep the dialog open so the number can be corrected.
                notify("warning", failureMessage(result, adding));
            }
        } catch {
            notify("error", "Unable to save phone number.");
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete() {
        if (deleteId === null) return;

        try {
            setDeleting(true);

            const result = await deleteTruecallerNumber(deleteId);

            if (result.success) {
                notify("success", "Phone number deleted successfully.");
                await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
            } else {
                notify("warning", "Unable to delete phone number.");
            }
        } catch {
            notify("error", "Unable to delete phone number.");
        } finally {
            setDeleting(false);
            setDeleteId(null);
            setConfirmOpen(false);
        }
    }

    async function handleToggle(row: TruecallerNumber) {
        try {
            await toggleTruecallerNumber(row.id);
            await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
        } catch {
            notify("error", "Unable to update phone number.");
        }
    }

    return (
        <Stack spacing={3}>
            <PageHeader
                title="Phone Numbers"
                subtitle="Manage the phone numbers analysed by the Truecaller collector. Enabled numbers are processed on every run; duplicates are skipped automatically."
                actions={
                    <Button
                        variant="contained"
                        startIcon={<AddRoundedIcon />}
                        onClick={() => setOpen(true)}
                    >
                        Add Phone Number
                    </Button>
                }
            />

            <TruecallerNumberTable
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
                title={selected === null ? "Add Phone Number" : "Edit Phone Number"}
                submitText={selected === null ? "Add" : "Save Changes"}
                onClose={() => {
                    setOpen(false);
                    setSelected(null);
                }}
                onSubmit={() => formRef.current?.submit()}
                loading={saving}
                submitDisabled={saving}
            >
                <TruecallerNumberForm
                    ref={formRef}
                    defaultValues={defaultValues}
                    onValidSubmit={handleSave}
                />
            </AppDialog>

            <ConfirmDialog
                open={confirmOpen}
                title="Delete Phone Number"
                message="Are you sure you want to delete this phone number?"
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
