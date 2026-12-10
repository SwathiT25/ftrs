import {
    Dialog,
    DialogTitle,
    DialogContent,
    DialogActions,
    Button,
    Typography,
} from "@mui/material";

import LoadingButton from "@mui/lab/LoadingButton";

interface Props {

    open: boolean;

    title: string;

    message: string;

    onCancel: () => void;

    onConfirm: () => void;

    loading?: boolean;

}

export default function ConfirmDialog({

    open,

    title,

    message,

    onCancel,

    onConfirm,

    loading = false,

}: Props) {

    return (

        <Dialog

            open={open}

            onClose={onCancel}

            maxWidth="xs"

            fullWidth

        >

            <DialogTitle>

                {title}

            </DialogTitle>

            <DialogContent>

                <Typography>

                    {message}

                </Typography>

            </DialogContent>

            <DialogActions>

                <Button

                    onClick={onCancel}

                >

                    Cancel

                </Button>

                <LoadingButton

                    color="error"

                    variant="contained"

                    onClick={onConfirm}

                    loading={loading}

                >

                    Delete

                </LoadingButton>

            </DialogActions>

        </Dialog>

    );

}