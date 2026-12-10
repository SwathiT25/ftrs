import {
    useMemo,
    useRef,
    useState,
} from "react";

import {
    useMutation,
    useQueryClient,
} from "@tanstack/react-query";

import {
    Button,
    Stack,
    Typography,
} from "@mui/material";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import AppDialog from "../../components/common/AppDialog/AppDialog";
import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import { useSnackbar } from "../../hooks/useSnackbar";

import AlertEmailTable from "../../components/alertEmails/AlertEmailTable";
import AlertEmailForm, {
    type AlertEmailFormHandle,
    type AlertEmailFormValues,
} from "../../components/alertEmails/AlertEmailForm";

import {
    createAlertEmail,
    updateAlertEmail,
    deleteAlertEmail,
} from "../../services/alertEmails";

import type { AlertEmail } from "../../types/alertEmail";

export default function SettingsAlertsPage() {

    const queryClient = useQueryClient();
    const snackbar = useSnackbar();

    const [formOpen, setFormOpen] = useState(false);
    const [formMode, setFormMode] = useState<"create" | "edit">("create");
    const [selectedAlertEmail, setSelectedAlertEmail] = useState<AlertEmail | null>(null);

    const [deleteOpen, setDeleteOpen] = useState(false);

    const formRef = useRef<AlertEmailFormHandle>(null);

    const defaultValues = useMemo<AlertEmailFormValues>(() => {

        if (selectedAlertEmail) {

            return {
                email: selectedAlertEmail.email,
                label: selectedAlertEmail.label ?? "",
                is_active: selectedAlertEmail.is_active,
            };

        }

        return {
            email: "",
            label: "",
            is_active: true,
        };

    }, [selectedAlertEmail]);

    const createMutation = useMutation({

        mutationFn: (values: AlertEmailFormValues) =>

            createAlertEmail({
                email: values.email,
                label: values.label ? values.label : undefined,
            }),

        onSuccess: async () => {

            await queryClient.invalidateQueries({ queryKey: ["alert-emails"] });

            setFormOpen(false);

            snackbar.showSnackbar("Alert email added successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to add alert email.", "error");

        },

    });

    const updateMutation = useMutation({

        mutationFn: (values: AlertEmailFormValues) =>

            updateAlertEmail(selectedAlertEmail!.id, {
                label: values.label ? values.label : null,
                is_active: values.is_active,
            }),

        onSuccess: async () => {

            await queryClient.invalidateQueries({ queryKey: ["alert-emails"] });

            setFormOpen(false);

            setSelectedAlertEmail(null);

            snackbar.showSnackbar("Alert email updated successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to update alert email.", "error");

        },

    });

    const toggleActiveMutation = useMutation({

        mutationFn: (row: AlertEmail) =>

            updateAlertEmail(row.id, { is_active: !row.is_active }),

        onSuccess: async () => {

            await queryClient.invalidateQueries({ queryKey: ["alert-emails"] });

            snackbar.showSnackbar("Alert email updated successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to update alert email.", "error");

        },

    });

    const deleteMutation = useMutation({

        mutationFn: () =>

            deleteAlertEmail(selectedAlertEmail!.id),

        onSuccess: async () => {

            await queryClient.invalidateQueries({ queryKey: ["alert-emails"] });

            setDeleteOpen(false);

            setSelectedAlertEmail(null);

            snackbar.showSnackbar("Alert email removed successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to remove alert email.", "error");

        },

    });

    function handleFormSubmit(values: AlertEmailFormValues) {

        if (formMode === "create") {

            createMutation.mutate(values);

        }
        else {

            updateMutation.mutate(values);

        }

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Alert Emails"

                subtitle="Manage who receives pipeline failure notifications"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => {

                            setSelectedAlertEmail(null);

                            setFormMode("create");

                            setFormOpen(true);

                        }}

                    >

                        Add Alert Email

                    </Button>

                }

            />

            <AlertEmailTable

                onEdit={(row) => {

                    setSelectedAlertEmail(row);

                    setFormMode("edit");

                    setFormOpen(true);

                }}

                onDelete={(row) => {

                    setSelectedAlertEmail(row);

                    setDeleteOpen(true);

                }}

                onToggleActive={(row) => {

                    toggleActiveMutation.mutate(row);

                }}

            />

            <AppDialog

                open={formOpen}

                title={formMode === "create" ? "Add Alert Email" : "Edit Alert Email"}

                submitText={formMode === "create" ? "Add" : "Save Changes"}

                onClose={() => {

                    setFormOpen(false);

                    setSelectedAlertEmail(null);

                }}

                onSubmit={() => formRef.current?.submit()}

                loading={createMutation.isPending || updateMutation.isPending}

            >

                <AlertEmailForm

                    ref={formRef}

                    mode={formMode}

                    defaultValues={defaultValues}

                    onValidSubmit={handleFormSubmit}

                />

            </AppDialog>

            <AppDialog

                open={deleteOpen}

                title="Remove Alert Email"

                submitText="Remove"

                onClose={() => {

                    setDeleteOpen(false);

                    setSelectedAlertEmail(null);

                }}

                onSubmit={() => deleteMutation.mutate()}

                loading={deleteMutation.isPending}

            >

                <Typography>

                    Remove <strong>{selectedAlertEmail?.email}</strong> from the alert list? It will stop receiving pipeline failure notifications.

                </Typography>

            </AppDialog>

            <AppSnackbar

                open={snackbar.open}

                message={snackbar.message}

                severity={snackbar.severity}

                onClose={() => snackbar.setOpen(false)}

            />

        </Stack>

    );

}
