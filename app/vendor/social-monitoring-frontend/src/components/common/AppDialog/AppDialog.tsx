import {
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    Button,
} from "@mui/material";

import LoadingButton from "@mui/lab/LoadingButton";

import type { ReactNode } from "react";

interface AppDialogProps {

    open: boolean;

    title: string;

    children: ReactNode;

    onClose: () => void;

    onSubmit?: () => void;

    submitText?: string;

    cancelText?: string;

    loading?: boolean;

    submitDisabled?: boolean;

}

export default function AppDialog({

    open,

    title,

    children,

    onClose,

    onSubmit,

    submitText = "Save",

    cancelText = "Cancel",

    loading = false,

    submitDisabled = false,


}: AppDialogProps) {

    return (

        <Dialog
            open={open}
            onClose={onClose}
            fullWidth
            maxWidth="md"
        >

            <DialogTitle>

                {title}

            </DialogTitle>

            <DialogContent dividers>

                {children}

            </DialogContent>

            <DialogActions>

                <Button
                    onClick={onClose}
                >
                    {cancelText}
                </Button>

                <LoadingButton
                    variant="contained"
                    onClick={onSubmit}
                    loading={loading}
                    disabled={submitDisabled}
                >
                    {submitText}
                </LoadingButton>

            </DialogActions>

        </Dialog>

    );

}