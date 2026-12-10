import {

    Button,

    Stack,

} from "@mui/material";

import { useMemo, useRef, useState } from "react";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSnackbar } from "../../hooks/useSnackbar";

import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";
import {
    createSource,
    updateSource,
    deleteSource,
    toggleSource,
} from "../../services/linkedinSources";

import ConfirmDialog from "../../components/common/ConfirmDialog/ConfirmDialog";
import LinkedinSourceForm, {
    type LinkedinSourceFormHandle,
    type LinkedinSourceFormValues,
} from "../../components/channels/LinkedinSourceForm";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import PageHeader from "../../components/common/PageHeader/PageHeader";

import AppDialog from "../../components/common/AppDialog/AppDialog";

import LinkedinSourceTable from "../../components/channels/LinkedinSourceTable";

import type { LinkedinSource } from "../../types/linkedinPipeline";


const emptyValues: LinkedinSourceFormValues = {

    name: "",

    url: "",

};

export default function LinkedInSourcesPage() {

    const [addOpen, setAddOpen] = useState(false);

    const [editOpen, setEditOpen] = useState(false);

    const [deleteOpen, setDeleteOpen] = useState(false);

    const [selectedSource, setSelectedSource] =
        useState<LinkedinSource | null>(null);

    const queryClient = useQueryClient();
    const snackbar = useSnackbar();

    const formRef = useRef<LinkedinSourceFormHandle>(null);

    const editDefaultValues = useMemo<LinkedinSourceFormValues>(() => {

        if (!selectedSource) {

            return emptyValues;

        }

        return {

            name: selectedSource.name,

            url: selectedSource.url,

        };

    }, [selectedSource]);

    const addMutation = useMutation({

        mutationFn: (values: LinkedinSourceFormValues) =>

            createSource(

                values.name,

                values.url,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["linkedin-sources"],

            });

            setAddOpen(false);

            snackbar.showSnackbar(

                "Source added successfully."

            );

        },

    });

    const editMutation = useMutation({

        mutationFn: (values: LinkedinSourceFormValues) =>

            updateSource(
                selectedSource!.id,
                values.name,
                values.url,
            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["linkedin-sources"],

            });

            setEditOpen(false);
            snackbar.showSnackbar(

                "Source updated successfully."

            );

            setSelectedSource(null);

        },

    });

    const deleteMutation = useMutation({

        mutationFn: () =>

            deleteSource(

                selectedSource!.id,

            ),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["linkedin-sources"],

            });

            setDeleteOpen(false);
            snackbar.showSnackbar(

                "Source deleted successfully."

            );

            setSelectedSource(null);

        },

    });

    const toggleMutation = useMutation({

        mutationFn: (id: number) =>

            toggleSource(id),

        onSuccess: async () => {

            await queryClient.invalidateQueries({

                queryKey: ["linkedin-sources"],

            });
            snackbar.showSnackbar(

                "Source updated successfully."

            );

        },

    });

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Sources"

                subtitle="Manage monitored LinkedIn sources"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => setAddOpen(true)}

                    >

                        Add Source

                    </Button>

                }

            />

            <LinkedinSourceTable

                onEdit={(row) => {

                    setSelectedSource(row);

                    setEditOpen(true);

                }}

                onDelete={(row) => {
                    setSelectedSource(row);
                    setDeleteOpen(true);
                }}

                onToggle={(row) => {

                    toggleMutation.mutate(row.id);

                }}

            />

            <AppDialog

                open={addOpen}

                title="Add Source"

                onClose={() => setAddOpen(false)}

                onSubmit={() => formRef.current?.submit()}

                loading={addMutation.isPending}

            >

                <LinkedinSourceForm

                    ref={formRef}

                    defaultValues={emptyValues}

                    onValidSubmit={(values) => addMutation.mutate(values)}

                />

            </AppDialog>

            <AppDialog

                open={editOpen}

                title="Edit Source"

                onClose={() => {

                    setEditOpen(false);

                    setSelectedSource(null);

                }}

                onSubmit={() => formRef.current?.submit()}

                loading={editMutation.isPending}

            >

                <LinkedinSourceForm

                    ref={formRef}

                    defaultValues={editDefaultValues}

                    onValidSubmit={(values) => editMutation.mutate(values)}

                />

            </AppDialog>

            <ConfirmDialog

                open={deleteOpen}

                title="Delete Source"

                message={`Delete "${selectedSource?.name}"?`}

                onCancel={() => {

                    setDeleteOpen(false);

                    setSelectedSource(null);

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
