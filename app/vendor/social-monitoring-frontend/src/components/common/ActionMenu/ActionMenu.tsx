import {
    IconButton,
    Menu,
    MenuItem,
} from "@mui/material";

import MoreVertRoundedIcon from "@mui/icons-material/MoreVertRounded";

import type { MouseEvent } from "react";
import { useState } from "react";

interface Props {

    onEdit?: () => void;

    onDelete?: () => void;

}

export default function ActionMenu({

    onEdit,

    onDelete,

}: Props) {

    const [anchorEl, setAnchorEl] =
        useState<null | HTMLElement>(null);

    const open = Boolean(anchorEl);

    function handleOpen(
        event: MouseEvent<HTMLButtonElement>
    ) {

        setAnchorEl(event.currentTarget);

    }

    function handleClose() {

        setAnchorEl(null);

    }

    return (

        <>

            <IconButton
                size="small"
                onClick={handleOpen}
            >

                <MoreVertRoundedIcon />

            </IconButton>

            <Menu
                anchorEl={anchorEl}
                open={open}
                onClose={handleClose}
            >

                <MenuItem
                    onClick={() => {

                        handleClose();

                        onEdit?.();

                    }}
                >

                    Edit

                </MenuItem>

                <MenuItem
                    onClick={() => {

                        handleClose();

                        onDelete?.();

                    }}
                >

                    Delete

                </MenuItem>

            </Menu>

        </>

    );

}