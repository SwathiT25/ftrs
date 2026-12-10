import {

    Button,

    Stack,

} from "@mui/material";
import {

    useQueryClient,

} from "@tanstack/react-query";

import { useMemo, useRef, useState } from "react";

import type { FacebookProfile } from "../../types/facebookProfile";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import {
    addProfile,
    updateProfile,
    deleteProfile,
    toggleProfile,
} from "../../services/facebookProfiles";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import FacebookProfileTable from "../../components/Facebookprofiles/FacebookProfileTable";

import FacebookProfileForm, {
    type FacebookProfileFormHandle,
    type FacebookProfileFormValues,
} from "../../components/Facebookprofiles/FacebookProfileForm";

import PageHeader from "../../components/common/PageHeader/PageHeader";

const emptyValues: FacebookProfileFormValues = {

    name: "",

    url: "",

};

export default function FacebookProfilesPage() {

    const [open, setOpen] = useState(false);

    const [confirmOpen, setConfirmOpen] =
        useState(false);
    const [snackbarOpen, setSnackbarOpen] = useState(false);

    const [snackbarMessage, setSnackbarMessage] = useState("");

    const [snackbarSeverity, setSnackbarSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    const [selectedProfile, setSelectedProfile] =
        useState<FacebookProfile | null>(null);

    const [deleteId, setDeleteId] =
        useState<number | null>(null);

    const queryClient = useQueryClient();

    const [saving, setSaving] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const formRef = useRef<FacebookProfileFormHandle>(null);

    const editDefaultValues = useMemo<FacebookProfileFormValues>(() => {

        if (!selectedProfile) {

            return emptyValues;

        }

        return {

            name: selectedProfile.name,

            url: selectedProfile.url,

        };

    }, [selectedProfile]);

    async function handleSaveProfile(values: FacebookProfileFormValues) {

        try {

            setSaving(true);

            const result = selectedProfile === null
                ? await addProfile(values.name, values.url)
                : await updateProfile(selectedProfile.id, values.name, values.url);

            if (result.success) {

                setSnackbarSeverity("success");

                setSnackbarMessage(
                    selectedProfile === null
                        ? "Profile added successfully."
                        : "Profile updated successfully."
                );

            }
            else {

                setSnackbarSeverity("warning");

                setSnackbarMessage(
                    selectedProfile === null
                        ? "Profile already exists."
                        : "Unable to update profile."
                );

            }

            setSnackbarOpen(true);
            await queryClient.invalidateQueries({
                queryKey: ["facebook-profiles"],
            });

            setSelectedProfile(null);

            setOpen(false);

            setSaving(false);

        }

        catch {

            setSaving(false);

            setSnackbarSeverity("error");

            setSnackbarMessage("Unable to save profile.");

            setSnackbarOpen(true);

        }

    }

    async function handleDeleteProfile() {

        if (deleteId === null) {

            return;

        }

        setDeleting(true);

        const result = await deleteProfile(

            deleteId

        );

        if (result.success) {

            setSnackbarSeverity("success");

            setSnackbarMessage(

                "Profile deleted successfully."

            );

            await queryClient.invalidateQueries({

                queryKey: ["facebook-profiles"],

            });

            setDeleting(false);

        }

        setDeleteId(null);

        setConfirmOpen(false);

        setSnackbarOpen(true);

    }

    async function handleToggleProfile(
        row: FacebookProfile,
    ) {

        await toggleProfile(

            row.id

        );

        await queryClient.invalidateQueries({

            queryKey: ["facebook-profiles"],

        });

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Profiles"

                subtitle="Manage monitored Facebook profiles"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => setOpen(true)}

                    >

                        Add Profile

                    </Button>

                }

            />

            <FacebookProfileTable

                onEdit={(row) => {

                    setSelectedProfile(row);

                    setOpen(true);

                }}

                onDelete={(row) => {

                    setDeleteId(row.id);

                    setConfirmOpen(true);

                }}

                onToggle={handleToggleProfile}

            />

            <AppDialog

                open={open}

                title={
                    selectedProfile === null
                        ? "Add Profile"
                        : "Edit Profile"
                }
                submitText={
                    selectedProfile === null
                        ? "Add"
                        : "Save Changes"
                }

                onClose={() => {

                    setOpen(false);

                    setSelectedProfile(null);

                }}
                onSubmit={() => formRef.current?.submit()}

                loading={saving}

                submitDisabled={saving}

            >

                <FacebookProfileForm

                    ref={formRef}

                    defaultValues={editDefaultValues}

                    onValidSubmit={handleSaveProfile}

                />

            </AppDialog>

            <ConfirmDialog

                open={confirmOpen}

                title="Delete Profile"

                message="Are you sure you want to delete this profile?"

                onCancel={() => {

                    setConfirmOpen(false);

                    setDeleteId(null);

                }}

                onConfirm={handleDeleteProfile}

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
